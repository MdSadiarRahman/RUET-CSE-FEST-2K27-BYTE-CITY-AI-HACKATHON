from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from app.compiler.compiler import compile_ruleset
from app.db.storage import AccountState, ProcessedEventRecord, SessionState, StoredResponse, ts_to_epoch_seconds
from app.engine.facts import FEATURE_KEYWORDS, compute_feature
from app.main import create_app


def _cust(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "ELDERLY",
        "age_band": "60+",
        "account_age_days": 900,
        "last_active_days": 10,
        "avg_monthly_out": 20000,
        "home_geo": "Rajshahi",
    }


def _rec(seq: int, payload: dict) -> ProcessedEventRecord:
    return ProcessedEventRecord(
        seq=seq,
        event_type=payload["type"],
        ts=payload["ts"],
        ts_epoch_s=ts_to_epoch_seconds(payload["ts"]),
        payload=payload,
        response=StoredResponse(status=200, body={"decision": "ACK"}),
    )


def test_every_single_one_of_49_features_computes_cleanly() -> None:
    """Verify all 49 concrete f.* keywords execute without error and return expected types."""
    sess = SessionState(
        session_id="S-EX",
        night_start="2026-12-10T22:00:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts={"A-1": AccountState("A-1", "C-1", balance=100000)},
    )
    events = [
        {"session_id": "S-EX", "seq": 2, "type": "LOGIN", "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00", "customer": _cust(), "device_id": "D-1", "geo": "Dhaka", "success": False},
        {"session_id": "S-EX", "seq": 3, "type": "LOGIN", "ts": "2026-12-10T22:35:00+06:00", "received_at": "2026-12-10T22:35:00+06:00", "customer": _cust(), "device_id": "D-2", "geo": "Dhaka", "success": True},
        {"session_id": "S-EX", "seq": 4, "type": "DEVICE_CHANGE", "ts": "2026-12-10T22:40:00+06:00", "received_at": "2026-12-10T22:40:00+06:00", "customer": _cust(), "old_device_id": "D-1", "new_device_id": "D-2"},
        {"session_id": "S-EX", "seq": 5, "type": "PASSWORD_RESET", "ts": "2026-12-10T22:42:00+06:00", "received_at": "2026-12-10T22:42:00+06:00", "customer": _cust(), "device_id": "D-2", "method": "CALL_CENTER"},
        {"session_id": "S-EX", "seq": 6, "type": "SIM_SWAP", "ts": "2026-12-10T22:44:00+06:00", "received_at": "2026-12-10T22:44:00+06:00", "customer": _cust()},
        {"session_id": "S-EX", "seq": 7, "type": "BILL_PAY", "ts": "2026-12-10T22:45:00+06:00", "received_at": "2026-12-10T22:45:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 500, "biller_category": "GAS"},
        {"session_id": "S-EX", "seq": 8, "type": "CARD_TXN", "ts": "2026-12-10T22:46:00+06:00", "received_at": "2026-12-10T22:46:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 80, "card_id": "CARD-1", "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}, "entry_mode": "ONLINE"},
        {"session_id": "S-EX", "seq": 9, "type": "MFS_CASHOUT", "ts": "2026-12-10T22:47:00+06:00", "received_at": "2026-12-10T22:47:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 3000, "agent_id": "AG-1", "geo": "Dhaka", "memo": "cash1"},
        {"session_id": "S-EX", "seq": 10, "type": "TRANSFER", "ts": "2026-12-10T22:48:00+06:00", "received_at": "2026-12-10T22:48:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 15000, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka", "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": None}, "memo": "টাকা"},
    ]
    for ev in events:
        sess.history.append(_rec(ev["seq"], ev))

    cur_transfer = {
        "session_id": "S-EX", "seq": 11, "type": "TRANSFER",
        "ts": "2026-12-10T22:50:00+06:00", "received_at": "2026-12-10T22:50:00+06:00",
        "customer": _cust(), "account_id": "A-1", "amount": 12000, "rail": "NPSB",
        "device_id": "D-1", "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": None},
    }
    cur_card = {
        "session_id": "S-EX", "seq": 12, "type": "CARD_TXN",
        "ts": "2026-12-10T22:50:00+06:00", "received_at": "2026-12-10T22:50:00+06:00",
        "customer": _cust(), "account_id": "A-1", "amount": 500, "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}, "entry_mode": "POS",
    }
    cur_mfs = {
        "session_id": "S-EX", "seq": 13, "type": "MFS_CASHOUT",
        "ts": "2026-12-10T22:50:00+06:00", "received_at": "2026-12-10T22:50:00+06:00",
        "customer": _cust(), "account_id": "A-1", "amount": 1000, "agent_id": "AG-2", "geo": "Dhaka",
    }

    for kw in sorted(FEATURE_KEYWORDS):
        # Compute against appropriate event type possessing the key
        target = cur_card if "card" in kw else (cur_mfs if "agents" in kw else cur_transfer)
        val = compute_feature(kw, target, sess)
        assert val is not None, f"{kw} unexpectedly returned None"

    assert compute_feature("f.last_memo", cur_transfer, sess) == "টাকা"
    assert compute_feature("f.last_reset_method", cur_transfer, sess) == "CALL_CENTER"
    assert compute_feature("f.new_device", cur_transfer, sess) == "D-2"
    assert compute_feature("f.dev_big_60m", cur_transfer, sess) == 1
    assert compute_feature("f.dev_fail_30m", cur_transfer, sess) == 1
    assert compute_feature("f.out_new_sum_90m", cur_transfer, sess) == 15000
    assert compute_feature("f.agents_90m", cur_mfs, sess) == 2


def test_compile_remaining_complex_feature_and_nesting_patterns() -> None:
    rs = {
        "version": "R-COMP",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the number of earlier transfers or MFS cash-outs of the same device "
                    "whose amount is at least 10000 in the 60 minutes before this event is at least 2, "
                    "and the number of earlier logins of the same device whose success equals false "
                    "in the 30 minutes before this event is 1 or more, "
                    "and the memo of the latest earlier transfer is missing or null, "
                    "then decline it as an account takeover, freeze the account, and don't check any further rules."
                ),
            },
            {
                "id": "R-2",
                "priority": 20,
                "enabled": True,
                "text": (
                    "If all of an empty list of conditions are met, which is always true, "
                    "and whether geo is the customer's home_geo equals false, "
                    "and whether the payee is new equals the number 1, "
                    "then hold it for the analysts as a social engineering scam, and keep checking the rest."
                ),
            },
        ],
    }
    compiled = compile_ruleset(rs)
    assert compiled.rules[0]["when"] == {
        "all": [
            {"fact": "f.dev_big_60m", "op": "gte", "value": 2},
            {"fact": "f.dev_fail_30m", "op": "gte", "value": 1},
            {"fact": "f.last_memo", "op": "is_missing", "value": None},
        ]
    }
    assert compiled.rules[1]["when"] == {
        "all": [
            {"all": []},
            {"fact": "txn.geo_is_home", "op": "eq", "value": False},
            {"fact": "counterparty.is_new", "op": "eq", "value": 1},
        ]
    }


@pytest.mark.asyncio
async def test_all_15_event_types_and_unicode_nfc_over_http(tmp_path: Path) -> None:
    app = create_app(db_path=str(tmp_path / "all15.db"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Test NFC decomposition (e + combining acute accent) vs composed é in contains_any
            rules = [
                {
                    "id": "R-NFC",
                    "priority": 5,
                    "enabled": True,
                    "text": (
                        'If the memo contains any of these, ignoring case: "caf\u00e9", '
                        "then hold it for the analysts as a social engineering scam, and keep checking the rest."
                    ),
                }
            ]
            events: List[Dict[str, Any]] = [
                {
                    "session_id": "S-15", "seq": 1, "type": "SESSION_START",
                    "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5, "gap_timeout_ms": 500,
                        "accounts": [
                            {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                            {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
                        ],
                        "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules},
                    },
                },
                {"session_id": "S-15", "seq": 2, "type": "LOGIN", "ts": "2026-12-10T22:01:00+06:00", "received_at": "2026-12-10T22:01:00+06:00", "customer": _cust(), "device_id": "D-1", "geo": "Dhaka", "success": True},
                {"session_id": "S-15", "seq": 3, "type": "DEVICE_CHANGE", "ts": "2026-12-10T22:02:00+06:00", "received_at": "2026-12-10T22:02:00+06:00", "customer": _cust(), "old_device_id": "D-1", "new_device_id": "D-2"},
                {"session_id": "S-15", "seq": 4, "type": "SIM_SWAP", "ts": "2026-12-10T22:03:00+06:00", "received_at": "2026-12-10T22:03:00+06:00", "customer": _cust()},
                {"session_id": "S-15", "seq": 5, "type": "PASSWORD_RESET", "ts": "2026-12-10T22:04:00+06:00", "received_at": "2026-12-10T22:04:00+06:00", "customer": _cust(), "device_id": "D-2", "method": "SMS_OTP"},
                {"session_id": "S-15", "seq": 6, "type": "BENEFICIARY_ADD", "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:00+06:00", "customer": _cust(), "beneficiary": {"account_id": "A-2", "bank": "BCB", "name": "B"}},
                {"session_id": "S-15", "seq": 7, "type": "SALARY_CREDIT", "ts": "2026-12-10T22:06:00+06:00", "received_at": "2026-12-10T22:06:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 2000, "source": "Corp"},
                {"session_id": "S-15", "seq": 8, "type": "REMITTANCE_IN", "ts": "2026-12-10T22:07:00+06:00", "received_at": "2026-12-10T22:07:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 3000, "source_country": "MY"},
                {"session_id": "S-15", "seq": 9, "type": "BILL_PAY", "ts": "2026-12-10T22:08:00+06:00", "received_at": "2026-12-10T22:08:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 500, "biller_category": "WATER"},
                {"session_id": "S-15", "seq": 10, "type": "CARD_TXN", "ts": "2026-12-10T22:09:00+06:00", "received_at": "2026-12-10T22:09:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 500, "card_id": "C1", "merchant": {"id": "M1", "category": "FOOD", "country": "BD"}, "entry_mode": "POS"},
                {"session_id": "S-15", "seq": 11, "type": "MFS_CASHOUT", "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 1000, "agent_id": "AG1", "geo": "Dhaka"},
                {"session_id": "S-15", "seq": 12, "type": "TRANSFER", "ts": "2026-12-10T22:11:00+06:00", "received_at": "2026-12-10T22:11:00+06:00", "customer": _cust(), "account_id": "A-1", "amount": 2000, "rail": "INTERNAL", "device_id": "D-2", "geo": "Dhaka", "counterparty": {"account_id": "A-2", "bank": "BCB", "name": "B", "first_seen": None}, "memo": "My Cafe\u0301"},
                {"session_id": "S-15", "seq": 13, "type": "ANALYST_VERDICT", "ts": "2026-12-10T22:12:00+06:00", "received_at": "2026-12-10T22:12:00+06:00", "ref_seq": 12, "verdict": "LEGIT"},
                {"session_id": "S-15", "seq": 14, "type": "RULES_UPDATE", "ts": "2026-12-10T22:13:00+06:00", "received_at": "2026-12-10T22:13:00+06:00", "rules": {"version": "V2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}},
                {"session_id": "S-15", "seq": 15, "type": "SESSION_END", "ts": "2026-12-10T22:14:00+06:00", "received_at": "2026-12-10T22:14:00+06:00"},
            ]
            for ev in events:
                r = await client.post("/decide", json=ev)
                assert r.status_code == 200
                body = r.json()
                if ev["seq"] == 12:
                    # NFD "Cafe\u0301" matched NFC "caf\u00e9" -> HOLD!
                    assert body["decision"] == "HOLD"
                    assert body["matched_rules"] == ["R-NFC"]
                    assert body["balance_after"] == 11000  # 10000+2000+3000-500-500-1000-2000
                elif ev["seq"] == 13:
                    assert body["decision"] == "ACK"
                    # Captured LEGIT -> receiver A-2 credited 2000 (5000 -> 7000)
                    assert app.state.store.get_session("S-15").accounts["A-2"].balance == 7000
