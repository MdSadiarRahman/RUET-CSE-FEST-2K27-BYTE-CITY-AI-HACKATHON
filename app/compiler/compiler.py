from __future__ import annotations

from typing import Any, Dict, List, Set

from app.compiler.condition_parser import parse_condition_text
from app.compiler.ir import CompilationError, CompiledRuleset
from app.compiler.outcome_parser import extract_outcome_and_condition
from app.engine.facts import ALL_NON_EVENT_KEYWORDS


def _collect_facts(cond: Dict[str, Any], out: Set[str]) -> None:
    if "fact" in cond:
        fact_name = cond["fact"]
        if fact_name in ALL_NON_EVENT_KEYWORDS:
            out.add(fact_name)
        return
    if "all" in cond:
        for c in cond["all"]:
            _collect_facts(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            _collect_facts(c, out)
    elif "not" in cond:
        _collect_facts(cond["not"], out)


def compile_ruleset(ruleset: Dict[str, Any]) -> CompiledRuleset:
    """
    Compile an incoming natural-English ruleset into deterministic IR sorted by
    (priority ASC, id ascending code-point order).
    Raises CompilationError on failure (caller emits HTTP 422 COMPILATION_FAILED).
    """
    try:
        version = str(ruleset["version"])
        default_obj = ruleset["default"]
        default_decision = str(default_obj["decision"])
        default_reason = str(default_obj["reason"])
        raw_rules = ruleset["rules"]
    except (KeyError, TypeError) as exc:
        raise CompilationError("Malformed ruleset envelope") from exc

    compiled_rules: List[Dict[str, Any]] = []
    referenced_set: Set[str] = set()

    for r in raw_rules:
        if not r.get("enabled", False):
            continue
        rid = str(r["id"])
        priority = int(r["priority"])
        text = str(r["text"])

        parsed_text, quotes = extract_outcome_and_condition(text)
        when_ast = parse_condition_text(parsed_text.condition_text, quotes)

        _collect_facts(when_ast, referenced_set)

        then_block: Dict[str, Any] = {
            "decision": parsed_text.decision,
            "reason": parsed_text.reason,
        }
        if parsed_text.decision == "DECLINE":
            then_block["freeze"] = parsed_text.freeze

        compiled_rules.append(
            {
                "id": rid,
                "priority": priority,
                "when": when_ast,
                "then": then_block,
                "stop": parsed_text.stop,
            }
        )

    compiled_rules.sort(key=lambda item: (item["priority"], item["id"]))
    return CompiledRuleset(
        version=version,
        default_decision=default_decision,
        default_reason=default_reason,
        rules=compiled_rules,
        referenced_facts=sorted(referenced_set),
    )
