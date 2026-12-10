from __future__ import annotations

from app.db.storage import (
    AccountState,
    ProcessedEventRecord,
    SessionState,
    StoredResponse,
    ts_to_epoch_seconds,
)
from app.engine.facts import (
    FEATURE_KEYWORDS,
    compute_builtin_fact,
    compute_feature,
    compute_response_facts,
    resolve_fact_value,
)


def _cust(cid: str = "C-1", avg: int = 30000, home: str = "Rajshahi") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": avg,
        "home_geo": home,
    }


def _add_hist(sess: SessionState, seq: int, payload: dict) -> None:
    rec = ProcessedEventRecord(
        seq=seq,
        event_type=payload["type"],
        ts=payload["ts"],
        ts_epoch_s=ts_to_epoch_seconds(payload["ts"]),
        payload=payload,
        response=StoredResponse(status=200, body={"decision": "ACK"}),
    )
    sess.processed_by_seq[seq] = rec
    sess.history.append(rec)


def _sess() -> SessionState:
    return SessionState(
        session_id="S-1",
        night_start="2026-12-10T22:30:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts={"A-1": AccountState("A-1", "C-1", balance=50000)},
    )


def test_feature_count_is_complete_49() -> None:
    assert len(FEATURE_KEYWORDS) == 49


def test_builtin_facts_and_calendar_days() -> None:
    sess = _sess()
    sess.confirmed_fraud_payees.add("X-BAD")
    _add_hist(
        sess,
        2,
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "BENEFICIARY_ADD",
            "ts": "2026-12-10T23:00:00+06:00",
            "received_at": "2026-12-10T23:00:00+06:00",
            "customer": _cust(),
            "beneficiary": {"account_id": "X-BAD", "bank": "EBL", "name": "Bad"},
        },
    )
    ev = {
        "session_id": "S-1",
        "seq": 3,
        "type": "TRANSFER",
        "ts": "2026-12-10T23:15:40+06:00",
        "received_at": "2026-12-10T23:15:40+06:00",
        "customer": _cust(avg=0, home="Rajshahi"),
        "account_id": "A-1",
        "amount": 155,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-BAD",
            "bank": "EBL",
            "name": "Bad",
            "first_seen": "2026-12-08",
        },
    }
    assert compute_builtin_fact("account.balance", ev, sess) == 50000
    assert compute_builtin_fact("txn.hour", ev, sess) == 23
    assert compute_builtin_fact("txn.geo_is_home", ev, sess) is False
    assert compute_builtin_fact("txn.amount_pct_of_monthly_avg", ev, sess) == 15500  # 155*100//max(1,0)
    assert compute_builtin_fact("counterparty.is_new", ev, sess) is False
    assert compute_builtin_fact("counterparty.first_seen_days", ev, sess) == 2
    assert compute_builtin_fact("counterparty.confirmed_fraud", ev, sess) is True
    assert compute_builtin_fact("counterparty.mins_since_beneficiary_add", ev, sess) == 15

    # CARD_TXN has no geo -> txn.geo_is_home is None
    card_ev = {
        "session_id": "S-1",
        "seq": 4,
        "type": "CARD_TXN",
        "ts": "2026-12-10T23:20:00+06:00",
        "received_at": "2026-12-10T23:20:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 100,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
    }
    assert compute_builtin_fact("txn.geo_is_home", card_ev, sess) is None
    assert compute_builtin_fact("counterparty.is_new", card_ev, sess) is None


def test_inclusive_boundaries_and_current_event_rules() -> None:
    sess = _sess()
    # At exactly t - 10m (23:10:00 vs 23:20:00) -> inclusive boundary MUST count!
    _add_hist(
        sess,
        2,
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T23:10:00+06:00",
            "received_at": "2026-12-10T23:10:00+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 500,
            "biller_category": "GAS",
        },
    )
    # Earlier MFS_CASHOUT at t - 29m with agent AG-1
    _add_hist(
        sess,
        3,
        {
            "session_id": "S-1",
            "seq": 3,
            "type": "MFS_CASHOUT",
            "ts": "2026-12-10T22:51:00+06:00",
            "received_at": "2026-12-10T22:51:00+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 1200,
            "agent_id": "AG-1",
            "geo": "Dhaka",
            "memo": "cash",
        },
    )

    cur_mfs = {
        "session_id": "S-1",
        "seq": 4,
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T23:20:00+06:00",
        "received_at": "2026-12-10T23:20:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 800,
        "agent_id": "AG-2",
        "geo": "Dhaka",
    }

    assert compute_feature("f.out_count_10m", cur_mfs, sess) == 1  # seq 2 at exact t-10m
    assert compute_feature("f.out_sum_30m", cur_mfs, sess) == 1700  # excludes current 800
    assert compute_feature("f.out_sum_30m_inc", cur_mfs, sess) == 2500  # includes current 800
    assert compute_feature("f.agents_90m", cur_mfs, sess) == 2  # AG-1 + current AG-2
    assert compute_feature("f.cash_max_45m", cur_mfs, sess) == 1200
    assert compute_feature("f.last_out_memo", cur_mfs, sess) == "cash"
    assert compute_feature("f.last_memo", cur_mfs, sess) is None  # no TRANSFER yet

    # Missing key on current event -> None (not 0!)
    assert compute_feature("f.dev_fail_30m", cur_mfs, sess) is None  # MFS_CASHOUT has no device_id
    assert compute_feature("f.card_30m", cur_mfs, sess) is None  # no card_id


def test_last_memo_overwritten_by_null_and_empty_string_present() -> None:
    sess = _sess()
    _add_hist(
        sess,
        2,
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:00:00+06:00",
            "received_at": "2026-12-10T23:00:00+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 100,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            "memo": "first",
        },
    )
    _add_hist(
        sess,
        3,
        {
            "session_id": "S-1",
            "seq": 3,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:05:00+06:00",
            "received_at": "2026-12-10T23:05:00+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 200,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            "memo": None,
        },
    )
    cur = {
        "session_id": "S-1",
        "seq": 4,
        "type": "BILL_PAY",
        "ts": "2026-12-10T23:10:00+06:00",
        "received_at": "2026-12-10T23:10:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 50,
        "biller_category": "ELECTRICITY",
        "memo": "",
    }
    assert compute_feature("f.last_memo", cur, sess) is None  # latest transfer had memo=None
    assert resolve_fact_value("event.memo", cur, sess) == ""  # "" is present

    facts_out = compute_response_facts(
        ["event.amount", "f.last_memo", "f.unknown_score", "f.out_count_15m"],
        cur,
        sess,
    )
    assert facts_out == {"f.last_memo": None, "f.out_count_15m": 2}


def test_card_max_120m_and_senders_and_cust_amt() -> None:
    sess = _sess()
    _add_hist(
        sess,
        2,
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "LOGIN",
            "ts": "2026-12-10T22:40:00+06:00",
            "received_at": "2026-12-10T22:40:00+06:00",
            "customer": _cust(),
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": False,
        },
    )
    _add_hist(
        sess,
        3,
        {
            "session_id": "S-1",
            "seq": 3,
            "type": "CARD_TXN",
            "ts": "2026-12-10T22:50:00+06:00",
            "received_at": "2026-12-10T22:50:00+06:00",
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 50,
            "card_id": "C-9",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "ONLINE",
        },
    )
    cur_card = {
        "session_id": "S-1",
        "seq": 4,
        "type": "CARD_TXN",
        "ts": "2026-12-10T22:55:00+06:00",
        "received_at": "2026-12-10T22:55:00+06:00",
        "customer": _cust(),
        "account_id": "A-1",
        "amount": 900,
        "card_id": "C-9",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "ONLINE",
    }
    assert compute_feature("f.small_card_10m", cur_card, sess) == 1
    assert compute_feature("f.card_max_30m", cur_card, sess) == 50  # excludes current 900
    assert compute_feature("f.card_max_120m", cur_card, sess) == 900  # includes current 900
    assert compute_feature("f.failed_logins_20m", cur_card, sess) == 1
    assert compute_feature("f.cust_amt_60m", cur_card, sess) == 0  # LOGIN has no amount
