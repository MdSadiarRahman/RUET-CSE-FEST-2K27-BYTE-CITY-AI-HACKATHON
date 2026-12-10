from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


@dataclass
class StoredResponse:
    status: int
    body: Dict[str, Any]


@dataclass
class AccountState:
    account_id: str
    customer_id: str
    balance: int
    frozen: bool = False


@dataclass
class HoldRecord:
    event_seq: int
    account_id: str
    amount: int
    dhaka_hour_bucket: str
    receiver_account_id: Optional[str] = None
    status: str = "OPEN"  # OPEN | RELEASED_FRAUD | CAPTURED_LEGIT


@dataclass
class ProcessedEventRecord:
    seq: int
    event_type: str
    ts: str
    ts_epoch_s: int
    payload: Dict[str, Any]
    response: StoredResponse
    is_valid_history: bool = True


@dataclass
class SessionState:
    session_id: str
    night_start: str
    night_end: str
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    next_expected_seq: int = 1
    accounts: Dict[str, AccountState] = field(default_factory=dict)
    ruleset_version: Optional[str] = None
    default_decision: str = "APPROVE"
    default_reason: str = "NONE"
    compiled_rules: List[Dict[str, Any]] = field(default_factory=list)
    referenced_facts: List[str] = field(default_factory=list)
    processed_by_seq: Dict[int, ProcessedEventRecord] = field(default_factory=dict)
    history: List[ProcessedEventRecord] = field(default_factory=list)
    holds: Dict[int, HoldRecord] = field(default_factory=dict)
    hold_capacity_used: Dict[str, int] = field(default_factory=dict)
    confirmed_fraud_payees: Set[str] = field(default_factory=set)

    @property
    def account_ids(self) -> Set[str]:
        return set(self.accounts.keys())


class NightWatchStore:
    """
    Hybrid in-memory + SQLite WAL storage.
    All writes are persisted synchronously inside SQLite transactions so state survives restarts,
    while in-memory dictionaries provide sub-millisecond read/feature speed under concurrency.
    """

    def __init__(self, db_path: str = "./data/night_watch.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self.sessions: Dict[str, SessionState] = {}
        self._hydrate_all()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        if self.db_path != ":memory:":
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                night_start TEXT NOT NULL,
                night_end TEXT NOT NULL,
                hold_capacity_per_hour INTEGER NOT NULL,
                gap_timeout_ms INTEGER NOT NULL,
                next_expected_seq INTEGER NOT NULL,
                ruleset_version TEXT,
                default_decision TEXT NOT NULL,
                default_reason TEXT NOT NULL,
                compiled_rules_json TEXT NOT NULL,
                referenced_facts_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS accounts (
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                account_id TEXT NOT NULL,
                customer_id TEXT NOT NULL,
                balance_text TEXT NOT NULL,
                frozen INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (session_id, account_id)
            );

            CREATE TABLE IF NOT EXISTS processed_events (
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                ts TEXT NOT NULL,
                ts_epoch_s INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                response_status INTEGER NOT NULL,
                response_json TEXT NOT NULL,
                is_valid_history INTEGER NOT NULL,
                PRIMARY KEY (session_id, seq)
            );

            CREATE TABLE IF NOT EXISTS holds (
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                event_seq INTEGER NOT NULL,
                account_id TEXT NOT NULL,
                receiver_account_id TEXT,
                amount_text TEXT NOT NULL,
                dhaka_hour_bucket TEXT NOT NULL,
                status TEXT NOT NULL,
                PRIMARY KEY (session_id, event_seq)
            );

            CREATE TABLE IF NOT EXISTS hold_hour_usage (
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                dhaka_hour_bucket TEXT NOT NULL,
                used_count INTEGER NOT NULL,
                PRIMARY KEY (session_id, dhaka_hour_bucket)
            );

            CREATE TABLE IF NOT EXISTS confirmed_fraud_payees (
                session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                counterparty_account_id TEXT NOT NULL,
                PRIMARY KEY (session_id, counterparty_account_id)
            );
            """
        )

    def _hydrate_all(self) -> None:
        cur = self._conn.cursor()
        for srow in cur.execute("SELECT * FROM sessions").fetchall():
            sid = srow["session_id"]
            st = SessionState(
                session_id=sid,
                night_start=srow["night_start"],
                night_end=srow["night_end"],
                hold_capacity_per_hour=srow["hold_capacity_per_hour"],
                gap_timeout_ms=srow["gap_timeout_ms"],
                next_expected_seq=srow["next_expected_seq"],
                ruleset_version=srow["ruleset_version"],
                default_decision=srow["default_decision"],
                default_reason=srow["default_reason"],
                compiled_rules=json.loads(srow["compiled_rules_json"]),
                referenced_facts=json.loads(srow["referenced_facts_json"]),
            )
            self.sessions[sid] = st

        for arow in cur.execute("SELECT * FROM accounts").fetchall():
            st = self.sessions[arow["session_id"]]
            st.accounts[arow["account_id"]] = AccountState(
                account_id=arow["account_id"],
                customer_id=arow["customer_id"],
                balance=int(arow["balance_text"]),
                frozen=bool(arow["frozen"]),
            )

        for erow in cur.execute(
            "SELECT * FROM processed_events ORDER BY session_id, seq ASC"
        ).fetchall():
            st = self.sessions[erow["session_id"]]
            rec = ProcessedEventRecord(
                seq=erow["seq"],
                event_type=erow["event_type"],
                ts=erow["ts"],
                ts_epoch_s=erow["ts_epoch_s"],
                payload=json.loads(erow["payload_json"]),
                response=StoredResponse(
                    status=erow["response_status"],
                    body=json.loads(erow["response_json"]),
                ),
                is_valid_history=bool(erow["is_valid_history"]),
            )
            st.processed_by_seq[rec.seq] = rec
            if rec.is_valid_history:
                st.history.append(rec)

        for hrow in cur.execute("SELECT * FROM holds").fetchall():
            st = self.sessions[hrow["session_id"]]
            st.holds[hrow["event_seq"]] = HoldRecord(
                event_seq=hrow["event_seq"],
                account_id=hrow["account_id"],
                receiver_account_id=hrow["receiver_account_id"],
                amount=int(hrow["amount_text"]),
                dhaka_hour_bucket=hrow["dhaka_hour_bucket"],
                status=hrow["status"],
            )

        for urow in cur.execute("SELECT * FROM hold_hour_usage").fetchall():
            st = self.sessions[urow["session_id"]]
            st.hold_capacity_used[urow["dhaka_hour_bucket"]] = urow["used_count"]

        for frow in cur.execute("SELECT * FROM confirmed_fraud_payees").fetchall():
            st = self.sessions[frow["session_id"]]
            st.confirmed_fraud_payees.add(frow["counterparty_account_id"])

    def get_session(self, session_id: str) -> Optional[SessionState]:
        return self.sessions.get(session_id)

    def create_session(
        self,
        session: SessionState,
        first_event: ProcessedEventRecord,
    ) -> None:
        """Atomically persist new session, accounts, and SESSION_START event."""
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            cur.execute(
                """
                INSERT INTO sessions (
                    session_id, night_start, night_end, hold_capacity_per_hour,
                    gap_timeout_ms, next_expected_seq, ruleset_version,
                    default_decision, default_reason, compiled_rules_json, referenced_facts_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.session_id,
                    session.night_start,
                    session.night_end,
                    session.hold_capacity_per_hour,
                    session.gap_timeout_ms,
                    session.next_expected_seq,
                    session.ruleset_version,
                    session.default_decision,
                    session.default_reason,
                    json.dumps(session.compiled_rules),
                    json.dumps(session.referenced_facts),
                ),
            )
            for acc in session.accounts.values():
                cur.execute(
                    """
                    INSERT INTO accounts (session_id, account_id, customer_id, balance_text, frozen)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (session.session_id, acc.account_id, acc.customer_id, str(acc.balance), int(acc.frozen)),
                )
            self._insert_processed_event(cur, session.session_id, first_event)
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise

        self.sessions[session.session_id] = session

    def persist_event_outcome(
        self,
        session: SessionState,
        record: Optional[ProcessedEventRecord] = None,
        *,
        update_accounts: Tuple[str, ...] = (),
        upsert_hold: Optional[HoldRecord] = None,
        update_hour_bucket: Optional[str] = None,
        add_fraud_payee: Optional[str] = None,
        update_ruleset: bool = False,
    ) -> None:
        """Atomically persist all state mutations from one processed seq (or gap advancement)."""
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            cur.execute(
                "UPDATE sessions SET next_expected_seq = ? WHERE session_id = ?",
                (session.next_expected_seq, session.session_id),
            )
            if update_ruleset:
                cur.execute(
                    """
                    UPDATE sessions
                    SET ruleset_version = ?, default_decision = ?, default_reason = ?,
                        compiled_rules_json = ?, referenced_facts_json = ?
                    WHERE session_id = ?
                    """,
                    (
                        session.ruleset_version,
                        session.default_decision,
                        session.default_reason,
                        json.dumps(session.compiled_rules),
                        json.dumps(session.referenced_facts),
                        session.session_id,
                    ),
                )
            for acc_id in update_accounts:
                acc = session.accounts[acc_id]
                cur.execute(
                    """
                    UPDATE accounts SET balance_text = ?, frozen = ?
                    WHERE session_id = ? AND account_id = ?
                    """,
                    (str(acc.balance), int(acc.frozen), session.session_id, acc_id),
                )
            if upsert_hold is not None:
                cur.execute(
                    """
                    INSERT INTO holds (
                        session_id, event_seq, account_id, receiver_account_id,
                        amount_text, dhaka_hour_bucket, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id, event_seq) DO UPDATE SET status = excluded.status
                    """,
                    (
                        session.session_id,
                        upsert_hold.event_seq,
                        upsert_hold.account_id,
                        upsert_hold.receiver_account_id,
                        str(upsert_hold.amount),
                        upsert_hold.dhaka_hour_bucket,
                        upsert_hold.status,
                    ),
                )
            if update_hour_bucket is not None:
                used = session.hold_capacity_used[update_hour_bucket]
                cur.execute(
                    """
                    INSERT INTO hold_hour_usage (session_id, dhaka_hour_bucket, used_count)
                    VALUES (?, ?, ?)
                    ON CONFLICT(session_id, dhaka_hour_bucket) DO UPDATE SET used_count = excluded.used_count
                    """,
                    (session.session_id, update_hour_bucket, used),
                )
            if add_fraud_payee is not None:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO confirmed_fraud_payees (session_id, counterparty_account_id)
                    VALUES (?, ?)
                    """,
                    (session.session_id, add_fraud_payee),
                )
            if record is not None:
                self._insert_processed_event(cur, session.session_id, record)
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    @staticmethod
    def _insert_processed_event(
        cur: sqlite3.Cursor,
        session_id: str,
        rec: ProcessedEventRecord,
    ) -> None:
        cur.execute(
            """
            INSERT INTO processed_events (
                session_id, seq, event_type, ts, ts_epoch_s,
                payload_json, response_status, response_json, is_valid_history
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                rec.seq,
                rec.event_type,
                rec.ts,
                rec.ts_epoch_s,
                json.dumps(rec.payload),
                rec.response.status,
                json.dumps(rec.response.body),
                int(rec.is_valid_history),
            ),
        )

    def close(self) -> None:
        self._conn.close()


def ts_to_epoch_seconds(ts: str) -> int:
    """Convert ISO timestamp string to integer UTC epoch seconds."""
    return int(datetime.fromisoformat(ts).timestamp())
