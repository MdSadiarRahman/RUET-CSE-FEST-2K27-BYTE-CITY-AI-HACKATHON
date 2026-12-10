from __future__ import annotations

import unicodedata
from typing import Any, Dict, List

from app.db.storage import SessionState
from app.engine.facts import compute_response_facts, resolve_fact_value
from app.engine.pipeline import RuleEvalOutcome

_DECISION_SEVERITY = {
    "APPROVE": 1,
    "HOLD": 2,
    "DECLINE": 3,
}


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_condition(
    cond: Dict[str, Any],
    event: Dict[str, Any],
    session: SessionState,
    cache: Dict[str, Any],
) -> bool:
    """
    Evaluate compiled rule AST strictly according to Rule Language §1.3 & §1.4.
    - Missing / null / type mismatch -> False for every operator except is_missing.
    - Booleans are NEVER integers.
    """
    if "all" in cond:
        return all(eval_condition(c, event, session, cache) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, event, session, cache) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], event, session, cache)

    fact_name = cond["fact"]
    op = cond["op"]
    expected = cond["value"]

    fact_val = resolve_fact_value(fact_name, event, session, cache)

    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    if op == "eq":
        return type(fact_val) is type(expected) and fact_val == expected

    if op == "neq":
        # §1.4: False if value is of a different JSON type than the fact
        if type(fact_val) is not type(expected):
            return False
        return fact_val != expected

    if op in ("gt", "gte", "lt", "lte"):
        if type(fact_val) is not int or type(expected) is not int:
            return False
        if op == "gt":
            return fact_val > expected
        if op == "gte":
            return fact_val >= expected
        if op == "lt":
            return fact_val < expected
        return fact_val <= expected

    if op == "in":
        if not isinstance(expected, list):
            return False
        return any(type(fact_val) is type(el) and fact_val == el for el in expected)

    if op == "not_in":
        if not isinstance(expected, list):
            return False
        return not any(type(fact_val) is type(el) and fact_val == el for el in expected)

    if op == "contains_any":
        if type(fact_val) is not str or not isinstance(expected, list):
            return False
        if not expected:
            return False
        norm_fact = _nfc_lower(fact_val)
        for el in expected:
            if type(el) is str and _nfc_lower(el) in norm_fact:
                return True
        return False

    return False


def evaluate_live_ruleset(session: SessionState, event: Dict[str, Any]) -> RuleEvalOutcome:
    """Evaluate all enabled compiled rules in priority order and collect required facts."""
    cache: Dict[str, Any] = {}
    facts = compute_response_facts(session.referenced_facts, event, session, cache)

    matched_ids: List[str] = []
    matched_outcomes: List[Dict[str, Any]] = []

    for rule in session.compiled_rules:
        if eval_condition(rule["when"], event, session, cache):
            matched_ids.append(rule["id"])
            matched_outcomes.append(rule["then"])
            if rule["stop"]:
                break

    if not matched_outcomes:
        return RuleEvalOutcome(
            decision=session.default_decision,
            reason_codes=[session.default_reason],
            matched_rules=[],
            freeze_flag=False,
            facts=facts,
        )

    # Combine matched outcomes (handles both single match and stop=false multi-match)
    best_decision = max(
        (o["decision"] for o in matched_outcomes),
        key=lambda d: _DECISION_SEVERITY.get(d, 0),
    )

    freeze_flag = False
    if best_decision == "DECLINE":
        freeze_flag = any(
            o["decision"] == "DECLINE" and bool(o.get("freeze", False))
            for o in matched_outcomes
        )

    ordered_reasons: List[str] = []
    for o in matched_outcomes:
        if o["decision"] != best_decision:
            continue
        r = o["reason"]
        if r != "NONE" and r not in ordered_reasons:
            ordered_reasons.append(r)
    if not ordered_reasons:
        ordered_reasons = ["NONE"]

    return RuleEvalOutcome(
        decision=best_decision,
        reason_codes=ordered_reasons,
        matched_rules=matched_ids,
        freeze_flag=freeze_flag,
        facts=facts,
    )
