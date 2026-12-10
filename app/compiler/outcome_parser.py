from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Tuple

from app.compiler.ir import CompilationError
from app.compiler.keywords import REASON_PHRASES


@dataclass(frozen=True)
class ParsedRuleText:
    condition_text: str
    decision: str
    reason: str
    freeze: bool
    stop: bool


def mask_quoted_strings(text: str) -> Tuple[str, List[str]]:
    """Replace double-quoted strings with __Q0__, __Q1__ placeholders."""
    quotes: List[str] = []

    def _repl(match: re.Match[str]) -> str:
        idx = len(quotes)
        quotes.append(match.group(1))
        return f"__Q{idx}__"

    # Normalize curly quotes only outside? Actually rule texts use straight ASCII quotes for open text values
    # and sometimes curly apostrophe ’ in contractions.
    masked = re.sub(r'"([^"]*)"', _repl, text)
    return masked, quotes


def unmask_string(token: str, quotes: List[str]) -> str:
    m = re.fullmatch(r"__Q(\d+)__", token.strip())
    if not m:
        return token
    return quotes[int(m.group(1))]


def extract_outcome_and_condition(raw_text: str) -> Tuple[ParsedRuleText, List[str]]:
    """
    Separate the outcome (decision, reason, freeze, stop) from the condition text.
    Supports both condition-first ('If ..., then ...') and outcome-first ('Decline it ... when ...').
    """
    text = raw_text.replace("’", "'").strip()
    text = re.sub(r"\s+", " ", text)
    masked, quotes = mask_quoted_strings(text)
    lower = masked.lower()

    # 1. Stop flag (always said per §1.7)
    if re.search(r"\bdon'?t check any further rules\b|\bdo not check any further rules\b", lower):
        stop = True
    elif re.search(r"\bkeep checking the rest\b", lower):
        stop = False
    else:
        raise CompilationError(f"Missing stop/continue phrase in rule: {raw_text}")

    # 2. Decision
    if re.search(r"\bdecline it\b", lower):
        decision = "DECLINE"
    elif re.search(r"\bhold it\b", lower):
        decision = "HOLD"
    elif re.search(r"\bapprove it\b", lower):
        decision = "APPROVE"
    else:
        raise CompilationError(f"Missing decision phrase in rule: {raw_text}")

    # 3. Freeze
    freeze = bool(re.search(r"\bfreeze the account\b", lower))
    if freeze and decision != "DECLINE":
        raise CompilationError(f"Freeze specified on non-DECLINE rule: {raw_text}")

    # 4. Reason (check longest phrases first)
    reason = None
    for phrase in sorted(REASON_PHRASES.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(phrase)}\b", lower):
            reason = REASON_PHRASES[phrase]
            break
    if reason is None:
        raise CompilationError(f"Missing fraud reason in rule: {raw_text}")

    # 5. Strip trailing stop sentence/clause first
    work = masked
    work = re.sub(
        r"(?:,\s*(?:and\s+)?|\.\s*)(?:(?:once|when)\s+that\s+matches,?\s*|if\s+(?:it|that)\s+matches,?\s*)?(?:don'?t check any further rules|do not check any further rules|keep checking the rest)\.?\s*$",
        "",
        work,
        flags=re.IGNORECASE,
    ).strip()
    work = work.rstrip(".").strip()

    # 6. Check whether outcome is at the start or at the end
    # Pattern A: Starts with "If ..." or "When ..."
    if re.match(r"^(?:if|when)\b", work, flags=re.IGNORECASE):
        # Cut off trailing outcome starting with ", then " / " then " / ", decline it" / ", hold it" / ", approve it"
        m_end = re.search(
            r"(?:,\s*then\b|\bthen\b|,\s*(?=(?:decline|hold|approve)\s+it\b))",
            work,
            flags=re.IGNORECASE,
        )
        if not m_end:
            raise CompilationError(f"Cannot locate outcome boundary in rule: {raw_text}")
        cond = work[: m_end.start()].strip()
        cond = re.sub(r"^(?:if|when)\s+", "", cond, flags=re.IGNORECASE).strip()
    else:
        # Pattern B: Outcome at the start: "<Outcome> when/if <condition>"
        m_split = re.search(r"\b(?:when|if)\b", work, flags=re.IGNORECASE)
        if not m_split:
            raise CompilationError(f"Cannot locate condition start in rule: {raw_text}")
        cond = work[m_split.end() :].strip()

    cond = cond.rstrip(",.;").strip()
    if not cond:
        raise CompilationError(f"Empty condition in rule: {raw_text}")

    return ParsedRuleText(
        condition_text=cond,
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
    ), quotes
