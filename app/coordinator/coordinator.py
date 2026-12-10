from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from app.compiler.compiler import compile_ruleset
from app.compiler.ir import CompilationError
from app.db.storage import (
    AccountState,
    NightWatchStore,
    ProcessedEventRecord,
    SessionState,
    StoredResponse,
    ts_to_epoch_seconds,
)
from app.engine.evaluator import evaluate_live_ruleset
from app.engine.ledger import LedgerMutation
from app.engine.pipeline import process_business_event
from app.schemas.responses import make_ack, payload_matches_duplicate
from app.validation.validator import (
    ValidationError,
    parse_raw_json_object,
    validate_event_schema,
    validate_session_accounts,
)


@dataclass
class PendingEvent:
    seq: int
    payload: Dict[str, Any]
    future: asyncio.Future[Tuple[int, Dict[str, Any]]]


@dataclass
class SessionRuntime:
    session_id: str
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: Dict[int, PendingEvent] = field(default_factory=dict)
    gap_deadlines: Dict[int, float] = field(default_factory=dict)
    timer_task: Optional[asyncio.Task[None]] = None
    timer_target_deadline: Optional[float] = None


class NightWatchCoordinator:
    """
    Coordinates synchronous HTTP /decide calls with:
    - Immediate 400 validation without consuming seq turns
    - Per-session strict seq ordering and 1500ms gap_timeout_ms buffering
    - Idempotent exact replay + 409 PAYLOAD_MISMATCH + 409 STALE_SEQ
    - 422 COMPILATION_FAILED handling on SESSION_START / RULES_UPDATE
    """

    def __init__(self, store: NightWatchStore, request_budget_s: float = 7.5) -> None:
        self.store = store
        self.request_budget_s = request_budget_s
        self._runtimes: Dict[str, SessionRuntime] = {}
        self._start_locks: Dict[str, asyncio.Lock] = {}

    def _get_runtime(self, session_id: str) -> SessionRuntime:
        rt = self._runtimes.get(session_id)
        if rt is None:
            rt = SessionRuntime(session_id=session_id)
            self._runtimes[session_id] = rt
        return rt

    def _get_start_lock(self, session_id: str) -> asyncio.Lock:
        lk = self._start_locks.get(session_id)
        if lk is None:
            lk = asyncio.Lock()
            self._start_locks[session_id] = lk
        return lk

    async def handle_decide(self, raw_bytes: bytes) -> Tuple[int, Dict[str, Any]]:
        """Process one incoming /decide HTTP body and return (status_code, body_dict)."""
        try:
            payload = parse_raw_json_object(raw_bytes)
            validate_event_schema(payload)
        except ValidationError as exc:
            return exc.status, {"error": exc.code}

        session_id: str = payload["session_id"]
        seq: int = payload["seq"]
        etype: str = payload["type"]

        if etype == "SESSION_START":
            return await self._handle_session_start(payload)

        session = self.store.get_session(session_id)
        if session is None:
            return 400, {"error": "UNKNOWN_SESSION"}

        try:
            validate_session_accounts(payload, session.account_ids)
        except ValidationError as exc:
            return exc.status, {"error": exc.code}

        rt = self._get_runtime(session_id)
        loop = asyncio.get_running_loop()
        wait_future: Optional[asyncio.Future[Tuple[int, Dict[str, Any]]]] = None

        async with rt.lock:
            # 1. Duplicate / payload mismatch against processed seqs
            existing = session.processed_by_seq.get(seq)
            if existing is not None:
                if payload_matches_duplicate(existing.payload, payload):
                    return existing.response.status, existing.response.body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Stale seq (night already advanced past this seq without it)
            if seq < session.next_expected_seq:
                return 409, {"error": "STALE_SEQ"}

            # 3. Duplicate / payload mismatch against currently buffered pending seq
            pending_existing = rt.pending.get(seq)
            if pending_existing is not None:
                if not payload_matches_duplicate(pending_existing.payload, payload):
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                wait_future = pending_existing.future
            else:
                fut: asyncio.Future[Tuple[int, Dict[str, Any]]] = loop.create_future()
                rt.pending[seq] = PendingEvent(seq=seq, payload=payload, future=fut)
                wait_future = fut
                self._advance_session_locked(session, rt)

        assert wait_future is not None
        try:
            return await asyncio.wait_for(asyncio.shield(wait_future), timeout=self.request_budget_s)
        except asyncio.TimeoutError:
            # Safety fallback if an upstream request somehow hits request budget
            async with rt.lock:
                self._force_expire_gaps_up_to(session, rt, seq)
                self._advance_session_locked(session, rt)
            if wait_future.done():
                return wait_future.result()
            return 500, {"error": "INTERNAL_TIMEOUT"}

    async def _handle_session_start(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        session_id: str = payload["session_id"]
        seq: int = payload["seq"]
        start_lock = self._get_start_lock(session_id)

        async with start_lock:
            existing_session = self.store.get_session(session_id)
            if existing_session is not None:
                rec = existing_session.processed_by_seq.get(seq)
                if rec is not None:
                    if payload_matches_duplicate(rec.payload, payload):
                        return rec.response.status, rec.response.body
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                if seq < existing_session.next_expected_seq:
                    return 409, {"error": "STALE_SEQ"}
                return 400, {"error": "INVALID_FIELD"}

            if seq != 1:
                return 400, {"error": "INVALID_FIELD"}

            cfg = payload["config"]
            accounts = {
                a["account_id"]: AccountState(
                    account_id=a["account_id"],
                    customer_id=a["customer_id"],
                    balance=a["balance"],
                    frozen=False,
                )
                for a in cfg["accounts"]
            }

            raw_rules = cfg["rules"]
            default_dec = raw_rules["default"]["decision"]
            default_reason = raw_rules["default"]["reason"]

            session = SessionState(
                session_id=session_id,
                night_start=cfg["night_start"],
                night_end=cfg["night_end"],
                hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                gap_timeout_ms=cfg["gap_timeout_ms"],
                next_expected_seq=2,
                accounts=accounts,
                ruleset_version=raw_rules.get("version"),
                default_decision=default_dec,
                default_reason=default_reason,
            )

            try:
                compiled = compile_ruleset(raw_rules)
                session.compiled_rules = compiled.rules
                session.referenced_facts = compiled.referenced_facts
                status = 200
                body = make_ack()
                is_valid_hist = True
            except CompilationError:
                session.compiled_rules = []
                session.referenced_facts = []
                status = 422
                body = {"error": "COMPILATION_FAILED"}
                is_valid_hist = False

            rec1 = ProcessedEventRecord(
                seq=1,
                event_type="SESSION_START",
                ts=payload["ts"],
                ts_epoch_s=ts_to_epoch_seconds(payload["ts"]),
                payload=payload,
                response=StoredResponse(status=status, body=body),
                is_valid_history=is_valid_hist,
            )
            session.processed_by_seq[1] = rec1
            if is_valid_hist:
                session.history.append(rec1)

            self.store.create_session(session, rec1)
            self._get_runtime(session_id)
            return status, body

    def _force_expire_gaps_up_to(
        self,
        session: SessionState,
        rt: SessionRuntime,
        target_seq: int,
    ) -> None:
        while session.next_expected_seq < target_seq and session.next_expected_seq not in rt.pending:
            rt.gap_deadlines.pop(session.next_expected_seq, None)
            session.next_expected_seq += 1

    def _advance_session_locked(self, session: SessionState, rt: SessionRuntime) -> None:
        """
        Execute all contiguous ready events starting at session.next_expected_seq.
        If blocked by a missing seq, register/maintain a single gap timer.
        Must be called with rt.lock held.
        """
        now = time.monotonic()

        # Expire any missing seqs whose gap deadline has already elapsed
        advanced_without_event = False
        while session.next_expected_seq not in rt.pending and rt.pending:
            dl = rt.gap_deadlines.get(session.next_expected_seq)
            if dl is not None and now >= dl:
                rt.gap_deadlines.pop(session.next_expected_seq, None)
                session.next_expected_seq += 1
                advanced_without_event = True
            else:
                break

        if advanced_without_event and session.next_expected_seq not in rt.pending:
            self.store.persist_event_outcome(session, record=None)

        # Process contiguous ready events in seq order
        while session.next_expected_seq in rt.pending:
            cur_seq = session.next_expected_seq
            entry = rt.pending.pop(cur_seq)
            rt.gap_deadlines.pop(cur_seq, None)

            status, body = self._execute_single_event_locked(session, entry.payload)
            session.next_expected_seq = cur_seq + 1
            if not entry.future.done():
                entry.future.set_result((status, body))

        # Clean up any stale gap_deadlines below next_expected_seq
        for stale_seq in [k for k in rt.gap_deadlines if k < session.next_expected_seq]:
            rt.gap_deadlines.pop(stale_seq, None)

        # Schedule timer if future seqs are waiting behind a gap
        if rt.pending:
            gap_s = session.gap_timeout_ms / 1000.0
            # Set deadline for EVERY currently missing seq up to max pending seq
            # so consecutive missing seqs share the same 1500ms wait window rather than chaining.
            max_pending_seq = max(rt.pending.keys())
            for missing_s in range(session.next_expected_seq, max_pending_seq):
                if missing_s not in rt.pending and missing_s not in rt.gap_deadlines:
                    rt.gap_deadlines[missing_s] = now + gap_s

            next_dl = rt.gap_deadlines.get(session.next_expected_seq)
            if next_dl is not None:
                self._ensure_timer_locked(session, rt, next_dl)
        else:
            if rt.timer_task is not None and not rt.timer_task.done():
                rt.timer_task.cancel()
                rt.timer_task = None
                rt.timer_target_deadline = None

    def _ensure_timer_locked(
        self,
        session: SessionState,
        rt: SessionRuntime,
        deadline: float,
    ) -> None:
        if (
            rt.timer_task is not None
            and not rt.timer_task.done()
            and rt.timer_target_deadline is not None
            and rt.timer_target_deadline <= deadline + 0.001
        ):
            return
        if rt.timer_task is not None and not rt.timer_task.done():
            rt.timer_task.cancel()

        rt.timer_target_deadline = deadline
        rt.timer_task = asyncio.create_task(self._gap_timer_worker(session.session_id, deadline))

    async def _gap_timer_worker(self, session_id: str, deadline: float) -> None:
        delay = deadline - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)

        session = self.store.get_session(session_id)
        if session is None:
            return
        rt = self._get_runtime(session_id)
        async with rt.lock:
            rt.timer_task = None
            rt.timer_target_deadline = None
            self._advance_session_locked(session, rt)

    def _execute_single_event_locked(
        self,
        session: SessionState,
        payload: Dict[str, Any],
    ) -> Tuple[int, Dict[str, Any]]:
        seq: int = payload["seq"]
        etype: str = payload["type"]
        mut = LedgerMutation()
        update_ruleset = False
        is_valid_history = True

        if etype == "RULES_UPDATE":
            raw_rules = payload["rules"]
            try:
                compiled = compile_ruleset(raw_rules)
                session.ruleset_version = compiled.version
                session.default_decision = compiled.default_decision
                session.default_reason = compiled.default_reason
                session.compiled_rules = compiled.rules
                session.referenced_facts = compiled.referenced_facts
                update_ruleset = True
                status = 200
                body = make_ack()
            except CompilationError:
                # Rule Language §1.8: previous ruleset stays in force; seq takes its turn with 422
                status = 422
                body = {"error": "COMPILATION_FAILED"}
                is_valid_history = False
        else:
            body, mut = process_business_event(session, payload, evaluate_live_ruleset)
            status = 200

        rec = ProcessedEventRecord(
            seq=seq,
            event_type=etype,
            ts=payload["ts"],
            ts_epoch_s=ts_to_epoch_seconds(payload["ts"]),
            payload=payload,
            response=StoredResponse(status=status, body=body),
            is_valid_history=is_valid_history,
        )
        session.processed_by_seq[seq] = rec
        if is_valid_history:
            session.history.append(rec)

        session.next_expected_seq = seq + 1
        self.store.persist_event_outcome(
            session,
            rec,
            update_accounts=tuple(mut.updated_accounts),
            upsert_hold=mut.upsert_hold,
            update_hour_bucket=mut.updated_hour_bucket,
            add_fraud_payee=mut.added_fraud_payee,
            update_ruleset=update_ruleset,
        )
        return status, body

    async def shutdown(self) -> None:
        """Cancel any active timers cleanly on application shutdown."""
        for rt in self._runtimes.values():
            if rt.timer_task is not None and not rt.timer_task.done():
                rt.timer_task.cancel()
