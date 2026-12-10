from __future__ import annotations

import pytest

from app.compiler.compiler import compile_ruleset
from app.compiler.ir import CompilationError
from app.db.storage import AccountState, SessionState
from app.engine.evaluator import eval_condition, evaluate_live_ruleset


def test_compile_night_0_r1_and_r2_exact_ast() -> None:
    r2 = {
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": (
                    "Decline it as an account takeover and freeze the account when three things come together: "
                    "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee "
                    "this customer has never paid before, and either the amount is at least 50000 Taka or this "
                    "account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment "
                    "or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
                ),
            },
            {
                "id": "R-ATO-03",
                "priority": 20,
                "enabled": True,
                "text": (
                    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
                    "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account "
                    "takeover, and keep checking the rest."
                ),
            },
        ],
    }

    compiled = compile_ruleset(r2)
    assert len(compiled.rules) == 2

    rule0 = compiled.rules[0]
    assert rule0["id"] == "R-ATO-02"
    assert rule0["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
    assert rule0["stop"] is True
    assert rule0["when"] == {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    }

    rule1 = compiled.rules[1]
    assert rule1["id"] == "R-ATO-03"
    assert rule1["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}
    assert rule1["stop"] is False
    assert rule1["when"] == {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    }

    # Check exact referenced facts (event.amount excluded)
    assert set(compiled.referenced_facts) == {
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
        "f.failed_logins_45m",
    }


def test_compile_night_0_r1_on_top_of_both() -> None:
    r1 = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
                    "they have never paid before, and on top of both of those either the amount is 50000 Taka "
                    "or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, "
                    "card payments or bill payments) in the 10 minutes before this one, then decline it as an "
                    "account takeover, freeze the account, and don't check any further rules."
                ),
            }
        ],
    }
    compiled = compile_ruleset(r1)
    assert compiled.rules[0]["when"] == {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    }


def test_compile_lists_contains_not_and_unknown_fact() -> None:
    rs = {
        "version": "R-X",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-2",
                "priority": 10,
                "enabled": True,
                "text": (
                    'If the memo contains any of these, ignoring case: "Cash", "invest", '
                    'and the merchant\'s country is none of these: "BD", '
                    'then hold it for the analysts as a social engineering scam, and keep checking the rest.'
                ),
            },
            {
                "id": "R-1",
                "priority": 10,  # Tie on priority -> R-1 sorted before R-2
                "enabled": True,
                "text": (
                    "If it is not the case that the customer's risk score is more than 80, "
                    "then approve it with no fraud reason, and keep checking the rest."
                ),
            },
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "text": "Broken text ignored because disabled",
            },
        ],
    }
    compiled = compile_ruleset(rs)
    assert [r["id"] for r in compiled.rules] == ["R-1", "R-2"]
    assert compiled.rules[0]["when"]["not"]["fact"].startswith("__UNKNOWN__:")
    # Unknown facts do NOT appear in referenced_facts
    assert compiled.referenced_facts == []

    # Check evaluation of unknown fact wrapped in NOT -> True!
    sess = SessionState(
        session_id="S-1",
        night_start="2026-12-10T22:30:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts={"A-1": AccountState("A-1", "C-1", balance=50000)},
        compiled_rules=compiled.rules,
        referenced_facts=compiled.referenced_facts,
    )
    ev = {
        "session_id": "S-1",
        "seq": 2,
        "type": "CARD_TXN",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 10,
            "last_active_days": 1,
            "avg_monthly_out": 1000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 500,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "TECH", "country": "US"},
        "entry_mode": "ONLINE",
        "memo": "my INVEST bonus",
    }
    res = evaluate_live_ruleset(sess, ev)
    # R-1 (APPROVE, NONE) + R-2 (HOLD, SOCIAL_ENGINEERING_SCAM) -> HOLD wins, matched both!
    assert res.matched_rules == ["R-1", "R-2"]
    assert res.decision == "HOLD"
    assert res.reason_codes == ["SOCIAL_ENGINEERING_SCAM"]


def test_strict_type_and_missing_semantics() -> None:
    sess = SessionState(
        session_id="S-1",
        night_start="2026-12-10T22:30:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts={"A-1": AccountState("A-1", "C-1", balance=1000)},
    )
    ev = {
        "session_id": "S-1",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 10,
            "last_active_days": 1,
            "avg_monthly_out": 1000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 100,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
    }
    # Bool != int (even for neq!)
    assert eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": 1}, ev, sess, {}) is False
    assert eval_condition({"fact": "counterparty.is_new", "op": "neq", "value": 1}, ev, sess, {}) is False
    # Missing fact is False even for neq and not_in!
    assert eval_condition({"fact": "event.memo", "op": "neq", "value": "abc"}, ev, sess, {}) is False
    assert eval_condition({"fact": "event.memo", "op": "not_in", "value": ["abc"]}, ev, sess, {}) is False
    assert eval_condition({"fact": "event.memo", "op": "is_missing", "value": None}, ev, sess, {}) is True
    # Empty list rules
    assert eval_condition({"fact": "event.rail", "op": "in", "value": []}, ev, sess, {}) is False
    assert eval_condition({"fact": "event.rail", "op": "not_in", "value": []}, ev, sess, {}) is True
    assert eval_condition({"all": []}, ev, sess, {}) is True
    assert eval_condition({"any": []}, ev, sess, {}) is False


def test_invalid_rule_triggers_compilation_error() -> None:
    with pytest.raises(CompilationError):
        compile_ruleset(
            {
                "version": "R-BAD",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-BAD",
                        "priority": 1,
                        "enabled": True,
                        "text": "Block this nonsense transaction somehow",
                    }
                ],
            }
        )


def test_hidden_fraud_family_rules_compilation() -> None:
    rs = {
        "version": "R-HIDDEN",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-CARD-01",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the number of earlier card payments of the same card (at most 100 Taka) "
                    "in the 10 minutes before this event is 3 or more, and the amount is more than 5000 Taka, "
                    "then decline it as card testing, freeze the account, and don't check any further rules."
                ),
            },
            {
                "id": "R-DORMANT-01",
                "priority": 20,
                "enabled": True,
                "text": (
                    "If the days since the customer's last activity before tonight is 90 or more, "
                    "and the percentage of the customer's average monthly outgoing amount is at least 200, "
                    "then hold it for the analysts as a dormant reactivation, and keep checking the rest."
                ),
            },
            {
                "id": "R-MULE-01",
                "priority": 30,
                "enabled": True,
                "text": (
                    "If the number of different source accounts among transfers of the same payee account "
                    "in the 60 minutes before this event (current event also counts) is at least 3, "
                    "then decline it as mule activity, and keep checking the rest."
                ),
            },
        ],
    }
    compiled = compile_ruleset(rs)
    assert compiled.rules[0]["when"] == {
        "all": [
            {"fact": "f.small_card_10m", "op": "gte", "value": 3},
            {"fact": "event.amount", "op": "gt", "value": 5000},
        ]
    }
    assert compiled.rules[1]["when"] == {
        "all": [
            {"fact": "event.customer.last_active_days", "op": "gte", "value": 90},
            {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 200},
        ]
    }
    assert compiled.rules[2]["when"] == {
        "fact": "f.senders_to_cp_60m",
        "op": "gte",
        "value": 3,
    }


def test_list_followed_by_and_condition_splits_cleanly() -> None:
    rs = {
        "version": "R-LIST",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-L1",
                "priority": 1,
                "enabled": True,
                "text": (
                    'If the memo contains any of these, ignoring case: "cash", "bonus", or "gift", '
                    'and the transfer rail is one of RTGS, NPSB, and the amount is 10000 Taka or more, '
                    "then hold it for the analysts as a social engineering scam, and don't check any further rules."
                ),
            }
        ],
    }
    compiled = compile_ruleset(rs)
    assert compiled.rules[0]["when"] == {
        "all": [
            {"fact": "event.memo", "op": "contains_any", "value": ["cash", "bonus", "gift"]},
            {"fact": "event.rail", "op": "in", "value": ["RTGS", "NPSB"]},
            {"fact": "event.amount", "op": "gte", "value": 10000},
        ]
    }


def test_negative_numbers_home_geo_and_shorthands() -> None:
    rs = {
        "version": "R-NEG",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-NEG-1",
                "priority": 1,
                "enabled": True,
                "text": (
                    'If the customer\'s home_geo is "Dhaka", and the available balance is -5 or more, '
                    "and the customer is an elderly customer, and the customer is aged 60 or more, "
                    "then decline it as a dormant reactivation. If it matches, don't check any further rules."
                ),
            }
        ],
    }
    compiled = compile_ruleset(rs)
    assert compiled.rules[0]["stop"] is True
    assert compiled.rules[0]["when"] == {
        "all": [
            {"fact": "event.customer.home_geo", "op": "eq", "value": "Dhaka"},
            {"fact": "account.balance", "op": "gte", "value": -5},
            {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
            {"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
        ]
    }


def test_multi_rule_winning_decision_filters_reason_codes() -> None:
    rs = {
        "version": "R-MULTI",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-H1",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the amount is 1000 Taka or more, then hold it for the analysts "
                    "as an account takeover, and keep checking the rest."
                ),
            },
            {
                "id": "R-D1",
                "priority": 20,
                "enabled": True,
                "text": (
                    "If the amount is 2000 Taka or more, then decline it as mule activity, "
                    "and keep checking the rest."
                ),
            },
            {
                "id": "R-D2",
                "priority": 30,
                "enabled": True,
                "text": (
                    "If the amount is 3000 Taka or more, then decline it as card testing, "
                    "and freeze the account, and don't check any further rules."
                ),
            },
        ],
    }
    compiled = compile_ruleset(rs)
    sess = SessionState(
        session_id="S-M",
        night_start="2026-12-10T22:30:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts={"A-1": AccountState("A-1", "C-1", balance=50000)},
        compiled_rules=compiled.rules,
        referenced_facts=compiled.referenced_facts,
    )
    ev = {
        "session_id": "S-M",
        "seq": 2,
        "type": "BILL_PAY",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 10,
            "last_active_days": 1,
            "avg_monthly_out": 1000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 5000,
        "biller_category": "GAS",
    }
    res = evaluate_live_ruleset(sess, ev)
    assert res.decision == "DECLINE"
    assert res.matched_rules == ["R-H1", "R-D1", "R-D2"]
    # Only reasons from DECLINE rules (winning decision), NOT HOLD's ACCOUNT_TAKEOVER!
    assert res.reason_codes == ["MULE_ACTIVITY", "CARD_TESTING"]
    assert res.freeze_flag is True




