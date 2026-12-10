from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.db.storage import SessionState
from app.engine.ledger import (
    LedgerMutation,
    apply_analyst_verdict,
    apply_money_in,
    apply_money_out_effect,
    check_hold_capacity_available,
    consume_hold_capacity,
)
from app.schemas.events import MONEY_IN_TYPES, MONEY_OUT_TYPES
from app.schemas.responses import make_ack


@dataclass
class RuleEvalOutcome:
    decision: str
    reason_codes: List[str]
    matched_rules: List[str]
    freeze_flag: bool
    facts: Dict[str, Any]


RuleEvalFn = Callable[[SessionState, Dict[str, Any]], RuleEvalOutcome]


def default_rule_eval(session: SessionState, event: Dict[str, Any]) -> RuleEvalOutcome:
    """Fallback evaluator returning ruleset default when no rules are configured."""
    return RuleEvalOutcome(
        decision=session.default_decision,
        reason_codes=[session.default_reason],
        matched_rules=[],
        freeze_flag=False,
        facts={},
    )


def _format_fact_value(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def _build_explanation(
    decision: str,
    reason_codes: List[str],
    matched_rules: List[str],
    facts: Optional[Dict[str, Any]] = None,
    note: Optional[str] = None,
) -> str:
    reasons_str = ", ".join(reason_codes) if reason_codes else "NONE"
    if note:
        base = f"{decision} ({reasons_str}): {note}"
    elif matched_rules:
        rules_str = ", ".join(matched_rules)
        base = f"{decision} by {rules_str} ({reasons_str})"
    else:
        base = f"{decision} by default ({reasons_str})"

    if facts:
        facts_str = ", ".join(f"{k}={_format_fact_value(v)}" for k, v in facts.items())
        return f"{base}; facts: {facts_str}."
    return f"{base}."


def process_business_event(
    session: SessionState,
    event: Dict[str, Any],
    rule_eval_fn: RuleEvalFn = default_rule_eval,
) -> Tuple[Dict[str, Any], LedgerMutation]:
    """
    Execute non-rule-compilation event through bank mechanics and decision pipeline.
    Returns (response_body, ledger_mutation).
    """
    etype = event["type"]

    if etype == "ANALYST_VERDICT":
        mut = apply_analyst_verdict(session, event["ref_seq"], event["verdict"])
        return make_ack(), mut

    if etype in MONEY_IN_TYPES:
        balance_after, mut = apply_money_in(session, event["account_id"], event["amount"])
        body = {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": balance_after,
            "explanation": _build_explanation(
                "APPROVE", ["NONE"], [], note="incoming credit"
            ),
        }
        return body, mut

    if etype not in MONEY_OUT_TYPES:
        return make_ack(), LedgerMutation()

    # Money-out 7-step pipeline (Problem Statement §10.2)
    account_id = event["account_id"]
    amount = event["amount"]
    acc = session.accounts[account_id]

    # Step 2: Frozen account
    if acc.frozen:
        body = {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": acc.balance,
            "explanation": _build_explanation(
                "DECLINE", ["ACCOUNT_FROZEN"], [], note="account is frozen"
            ),
        }
        return body, LedgerMutation()

    # Step 3: Funds check
    if acc.balance < amount:
        body = {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": acc.balance,
            "explanation": _build_explanation(
                "DECLINE", ["INSUFFICIENT_FUNDS"], [], note="insufficient available balance"
            ),
        }
        return body, LedgerMutation()

    # Step 4: Rule engine
    outcome = rule_eval_fn(session, event)
    final_decision = outcome.decision
    reason_codes = list(outcome.reason_codes) if outcome.reason_codes else ["NONE"]
    matched_rules = list(outcome.matched_rules)
    freeze_flag = outcome.freeze_flag
    facts = dict(outcome.facts)

    mut = LedgerMutation()

    # Step 5: Hold capacity
    if final_decision == "HOLD":
        has_cap, bucket = check_hold_capacity_available(session, event["ts"])
        if not has_cap:
            final_decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            consume_hold_capacity(session, bucket, mut)

    # Steps 6 & 7: Freeze + apply money effect
    balance_after, actions = apply_money_out_effect(
        session=session,
        event=event,
        final_decision=final_decision,
        freeze_account=freeze_flag,
        mut=mut,
    )

    body = {
        "decision": final_decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "facts": facts,
        "explanation": _build_explanation(final_decision, reason_codes, matched_rules, facts),
    }
    return body, mut
