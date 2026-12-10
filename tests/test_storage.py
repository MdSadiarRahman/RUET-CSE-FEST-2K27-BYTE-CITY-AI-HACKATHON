from __future__ import annotations

from pathlib import Path

from app.db.storage import (
    AccountState,
    HoldRecord,
    NightWatchStore,
    ProcessedEventRecord,
    SessionState,
    StoredResponse,
    ts_to_epoch_seconds,
)


def test_sqlite_persistence_and_hydration(tmp_path: Path) -> None:
    db_file = str(tmp_path / "test.db")
    store1 = NightWatchStore(db_file)

    big_balance = 10_000_000_000_000  # > 32-bit integer
    sess = SessionState(
        session_id="S-100",
        night_start="2026-12-10T22:30:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        next_expected_seq=2,
        accounts={"A-1": AccountState("A-1", "C-1", balance=big_balance)},
        ruleset_version="R-1",
    )
    rec1 = ProcessedEventRecord(
        seq=1,
        event_type="SESSION_START",
        ts="2026-12-10T22:30:00+06:00",
        ts_epoch_s=ts_to_epoch_seconds("2026-12-10T22:30:00+06:00"),
        payload={"session_id": "S-100", "seq": 1, "type": "SESSION_START"},
        response=StoredResponse(status=200, body={"decision": "ACK"}),
    )
    sess.processed_by_seq[1] = rec1
    sess.history.append(rec1)
    store1.create_session(sess, rec1)

    # Simulate event mutation + hold + fraud payee
    sess.accounts["A-1"].balance -= 5000
    sess.accounts["A-1"].frozen = True
    sess.hold_capacity_used["2026-12-10T22"] = 1
    sess.confirmed_fraud_payees.add("X-999")
    sess.next_expected_seq = 3
    hold = HoldRecord(
        event_seq=2,
        account_id="A-1",
        amount=5000,
        dhaka_hour_bucket="2026-12-10T22",
        status="OPEN",
    )
    sess.holds[2] = hold
    rec2 = ProcessedEventRecord(
        seq=2,
        event_type="TRANSFER",
        ts="2026-12-10T22:45:00+06:00",
        ts_epoch_s=ts_to_epoch_seconds("2026-12-10T22:45:00+06:00"),
        payload={"session_id": "S-100", "seq": 2, "type": "TRANSFER"},
        response=StoredResponse(status=200, body={"decision": "HOLD"}),
    )
    sess.processed_by_seq[2] = rec2
    sess.history.append(rec2)
    store1.persist_event_outcome(
        sess,
        rec2,
        update_accounts=("A-1",),
        upsert_hold=hold,
        update_hour_bucket="2026-12-10T22",
        add_fraud_payee="X-999",
    )
    store1.close()

    # Re-open from disk and verify hydration
    store2 = NightWatchStore(db_file)
    loaded = store2.get_session("S-100")
    assert loaded is not None
    assert loaded.next_expected_seq == 3
    assert loaded.accounts["A-1"].balance == big_balance - 5000
    assert loaded.accounts["A-1"].frozen is True
    assert loaded.holds[2].status == "OPEN"
    assert loaded.hold_capacity_used["2026-12-10T22"] == 1
    assert "X-999" in loaded.confirmed_fraud_payees
    assert len(loaded.history) == 2
    store2.close()
