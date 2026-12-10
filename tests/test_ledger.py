from __future__ import annotations

from app.db.storage import (
    AccountState,
    ProcessedEventRecord,
    SessionState,
    StoredResponse,
    ts_to_epoch_seconds,
)
from app.engine.pipeline import RuleEvalOutcome, process_business_event


def _make_session(cap: int = 2) -> SessionState:
    return SessionState(
        session_id="S-1",
        night_start="2026-12-10T22:30:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=cap,
        gap_timeout_ms=1500,
        accounts={
            "A-1": AccountState("A-1", "C-1", balance=10000),
            "A-2": AccountState("A-2", "C-2", balance=1000, frozen=False),
        },
    )


def _transfer_event(seq: int, amount: int, *, rail: str = "NPSB", cp: str = "X-1", ts: str = "2026-12-10T23:10:00+06:00") -> dict:
    return {
        "session_id": "S-1",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 20000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp,
            "bank": "Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }


def _store_ev(sess: SessionState, ev: dict, resp: dict) -> None:
    rec = ProcessedEventRecord(
        seq=ev["seq"],
        event_type=ev["type"],
        ts=ev["ts"],
        ts_epoch_s=ts_to_epoch_seconds(ev["ts"]),
        payload=ev,
        response=StoredResponse(status=200, body=resp),
    )
    sess.processed_by_seq[ev["seq"]] = rec
    sess.history.append(rec)


def test_freeze_and_credit_even_when_frozen() -> None:
    sess = _make_session()
    ev = _transfer_event(2, 4000)

    def freeze_eval(_s, _e):
        return RuleEvalOutcome("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], True, {"f.x": 1})

    resp, _ = process_business_event(sess, ev, freeze_eval)
    assert resp["decision"] == "DECLINE"
    assert resp["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert resp["balance_after"] == 10000
    assert sess.accounts["A-1"].frozen is True

    # Next money-out blocked at step 2 (rule engine NOT reached -> no facts)
    ev3 = _transfer_event(3, 100)
    resp3, _ = process_business_event(sess, ev3, freeze_eval)
    assert resp3["decision"] == "DECLINE"
    assert resp3["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert resp3["matched_rules"] == []
    assert resp3["actions"] == []
    assert "facts" not in resp3

    # Money-in STILL credits frozen account
    sal = {
        "session_id": "S-1",
        "seq": 4,
        "type": "SALARY_CREDIT",
        "ts": "2026-12-10T23:15:00+06:00",
        "received_at": "2026-12-10T23:15:00+06:00",
        "customer": ev["customer"],
        "account_id": "A-1",
        "amount": 5000,
        "source": "Employer",
    }
    resp4, _ = process_business_event(sess, sal)
    assert resp4["decision"] == "APPROVE"
    assert resp4["balance_after"] == 15000


def test_insufficient_funds_before_rules() -> None:
    sess = _make_session()
    ev = _transfer_event(2, 50000)
    resp, _ = process_business_event(sess, ev)
    assert resp["decision"] == "DECLINE"
    assert resp["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert resp["balance_after"] == 10000
    assert "facts" not in resp


def test_hold_capacity_and_analyst_verdict_internal_transfer() -> None:
    sess = _make_session(cap=1)

    def hold_eval(_s, _e):
        return RuleEvalOutcome("HOLD", ["ACCOUNT_TAKEOVER"], ["R-H"], False, {})

    # Hold 1 consumes hour 23 capacity and reserves 3000 from A-1 (not yet credited to A-2)
    ev2 = _transfer_event(2, 3000, rail="INTERNAL", cp="A-2", ts="2026-12-10T23:10:00+06:00")
    r2, _ = process_business_event(sess, ev2, hold_eval)
    _store_ev(sess, ev2, r2)
    assert r2["decision"] == "HOLD"
    assert r2["balance_after"] == 7000
    assert sess.accounts["A-2"].balance == 1000

    # Hold 2 in same hour exceeds capacity -> APPROVE + HOLD_CAPACITY_EXCEEDED + INTERNAL credit!
    ev3 = _transfer_event(3, 2000, rail="INTERNAL", cp="A-2", ts="2026-12-10T23:20:00+06:00")
    r3, _ = process_business_event(sess, ev3, hold_eval)
    _store_ev(sess, ev3, r3)
    assert r3["decision"] == "APPROVE"
    assert r3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert r3["matched_rules"] == ["R-H"]
    assert r3["balance_after"] == 5000
    assert sess.accounts["A-2"].balance == 3000

    # Verdict LEGIT on seq 2 captures hold and credits A-2, capacity does NOT come back
    v4 = {
        "session_id": "S-1",
        "seq": 4,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T23:25:00+06:00",
        "received_at": "2026-12-10T23:25:00+06:00",
        "ref_seq": 2,
        "verdict": "LEGIT",
    }
    r4, _ = process_business_event(sess, v4)
    assert r4["decision"] == "ACK"
    assert sess.accounts["A-2"].balance == 6000
    assert sess.hold_capacity_used["2026-12-10T23"] == 1

    # Duplicate verdict on seq 2 changes nothing
    r4b, _ = process_business_event(sess, v4)
    assert sess.accounts["A-2"].balance == 6000


def test_hold_release_fraud_and_confirmed_fraud_payee() -> None:
    sess = _make_session(cap=5)

    def hold_eval(_s, _e):
        return RuleEvalOutcome("HOLD", ["MULE_ACTIVITY"], ["R-M"], False, {})

    ev2 = _transfer_event(2, 4000, rail="NPSB", cp="X-777")
    r2, _ = process_business_event(sess, ev2, hold_eval)
    _store_ev(sess, ev2, r2)
    assert sess.accounts["A-1"].balance == 6000

    # Approved transfer to X-888 then later FRAUD verdict still marks X-888 confirmed_fraud
    ev3 = _transfer_event(3, 1000, rail="NPSB", cp="X-888")
    r3, _ = process_business_event(sess, ev3)
    _store_ev(sess, ev3, r3)
    assert sess.accounts["A-1"].balance == 5000

    v4 = {
        "session_id": "S-1",
        "seq": 4,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T23:30:00+06:00",
        "received_at": "2026-12-10T23:30:00+06:00",
        "ref_seq": 2,
        "verdict": "FRAUD",
    }
    process_business_event(sess, v4)
    assert sess.accounts["A-1"].balance == 9000  # 4000 released
    assert "X-777" in sess.confirmed_fraud_payees

    v5 = {
        "session_id": "S-1",
        "seq": 5,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T23:35:00+06:00",
        "received_at": "2026-12-10T23:35:00+06:00",
        "ref_seq": 3,
        "verdict": "FRAUD",
    }
    process_business_event(sess, v5)
    assert sess.accounts["A-1"].balance == 9000  # ev3 was APPROVE, no refund
    assert "X-888" in sess.confirmed_fraud_payees
