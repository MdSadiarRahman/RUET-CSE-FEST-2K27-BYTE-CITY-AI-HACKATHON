from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.compiler.ir import CompilationError
from app.compiler.keywords import (
    ALLOWED_WINDOWS_FAILED_LOGINS,
    ALLOWED_WINDOWS_OUT_COUNT,
    ALLOWED_WINDOWS_OUT_SUM,
    ENUM_PHRASES,
    PLAIN_ENUM_VALUE_MAP,
    PLAIN_EVENT_TYPE_MAP,
)

# Parenthetical explanatory notes like "(transfers, MFS cash-outs, card payments or bill payments)"
_PAREN_RE = re.compile(r"\([^)]*\)")


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip()).strip(" ,.;:")


def _extract_value_token(raw: str, quotes: List[str]) -> Any:
    """Parse typed literal per Rule Language §1.7 (booleans, null, typed markers, ints, quoted strings, enums)."""
    s = _clean_text(raw)
    low = s.lower()

    # Explicit type wrappers (§1.7: "the number 1", "the string \"7000\"")
    m_num_wrap = re.fullmatch(r"(?:the\s+)?number\s+(-?\d+)", low)
    if m_num_wrap:
        return int(m_num_wrap.group(1))

    m_str_wrap = re.fullmatch(r"(?:the\s+)?string\s+__q(\d+)__", low)
    if m_str_wrap:
        return quotes[int(m_str_wrap.group(1))]

    # Exact quoted token
    m_q = re.fullmatch(r"__Q(\d+)__", s)
    if m_q:
        return quotes[int(m_q.group(1))]

    # Booleans & null
    if low in ("true", "the boolean true"):
        return True
    if low in ("false", "the boolean false"):
        return False
    if low == "null":
        return None

    # Integer with optional unit ("50000 Taka", "60 minutes", "-5")
    m_int = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?", low)
    if m_int:
        return int(m_int.group(1))

    # Plain enum or event type name
    if low in PLAIN_ENUM_VALUE_MAP:
        return PLAIN_ENUM_VALUE_MAP[low]
    if low in PLAIN_EVENT_TYPE_MAP:
        return PLAIN_EVENT_TYPE_MAP[low]

    # Quoted token embedded at end
    m_q_any = re.search(r"__Q(\d+)__", s)
    if m_q_any:
        return quotes[int(m_q_any.group(1))]

    return s


def _extract_list_values(raw: str, quotes: List[str]) -> List[Any]:
    """Parse a spoken list of elements in order (handles single element, 'A, B, or C', 'A and B', etc.)."""
    s = _clean_text(raw)
    low = s.lower()
    if "empty list" in low:
        return []

    # Strip trailing ", which is ..." if present
    s = re.sub(r",?\s*which is\b.*$", "", s, flags=re.IGNORECASE).strip()

    # If all items are quoted tokens, preserve exact quote order
    q_matches = re.findall(r"__Q(\d+)__", s)
    # Check if there are non-quote tokens outside separators
    stripped_quotes = re.sub(r"__Q\d+__", "", s)
    stripped_quotes = re.sub(r"\b(?:and|or|the|string|number|values?|these)\b|[,:\s]", "", stripped_quotes, flags=re.IGNORECASE)
    if q_matches and not stripped_quotes and not re.search(r"-?\d+", re.sub(r"__Q\d+__", "", s)):
        return [quotes[int(idx)] for idx in q_matches]

    # Split by commas and trailing 'or'/'and'
    # Replace ", or " / ", and " / " or " / " and " carefully
    parts = re.split(r"\s*,\s*(?:(?:or|and)\s+)?|\s+(?:or|and)\s+", s, flags=re.IGNORECASE)
    out: List[Any] = []
    for p in parts:
        p = _clean_text(p)
        if not p:
            continue
        out.append(_extract_value_token(p, quotes))
    return out


def _extract_window_minutes(low: str) -> Optional[int]:
    m = re.search(
        r"\b(?:in|during|over|within)\s+(?:the\s+)?(?:last\s+|past\s+|previous\s+)?(\d+)\s+minutes?(?:\s+before)?\b",
        low,
    )
    if m:
        return int(m.group(1))
    return None


def _match_feature_or_fact_subject(
    subj_low: str,
    window: Optional[int],
    full_low: str,
    raw_low: str = "",
) -> str:
    """
    Map the subject phrase of a leaf condition to the exact Keyword Table name,
    or '__UNKNOWN__:<slug>' if the phrase names something not in the Keyword Table.
    Checks most-specific historical features first, then built-in facts, then event.* fields.
    """
    s = _clean_text(subj_low)
    w = window if window is not None else _extract_window_minutes(full_low)
    raw_combined = raw_low or full_low

    # 1. Historical Features (f.*)
    # Latest fields (word order independent: "the latest memo" or "memo of the latest earlier transfer")
    if "memo" in s and ("last" in s or "latest" in s or "most recent" in s or "earlier" in s):
        if "cash-out" in s or "cashout" in s or "outgoing" in s:
            return "f.last_out_memo"
        return "f.last_memo"
    if "method" in s and ("last" in s or "latest" in s or "most recent" in s or "earlier" in s):
        return "f.last_reset_method"
    if "new device" in s and ("last" in s or "latest" in s or "most recent" in s or "earlier" in s or "device change" in s):
        return "f.new_device"

    # Minutes since
    if "minutes" in full_low and ("since" in s or "ago" in full_low or "passed" in s) and "beneficiary" not in s:
        if "sim swap" in s or "sim was swapped" in full_low or "sim card was replaced" in full_low:
            return "f.mins_since_sim_swap"
        if "device change" in s or "moved the account" in s:
            return "f.mins_since_device_change"
        if "password reset" in s or "password was reset" in full_low:
            return "f.mins_since_reset"
        if "failed" in s or "fail" in s or "unsuccessful" in s or "false" in s or "did not" in s:
            return "f.mins_since_fail"
        if "login" in s or "log in" in s or "logged in" in s:
            return "f.mins_since_login"
        if "outgoing" in s or ("transfer" in s and "mfs" in s):
            return "f.mins_since_out"

    # Distinct counts
    if "different" in s or "distinct" in s:
        if "agent" in s and w == 90:
            return "f.agents_90m"
        if "device" in s and "customer" in s and w == 60:
            return "f.devices_60m"
        if ("customer" in s or "people" in s) and "device" in s and w == 60:
            return "f.dev_people_60m"
        if ("account" in s or "sender" in s or "payer" in s) and ("payee" in s or "counterparty" in s):
            if w == 30:
                return "f.cp_senders_30m"
            if w == 15:
                return "f.senders_15m"
            if w == 60:
                if "also counts" in raw_combined or "including" in raw_combined or "current event" in raw_combined:
                    return "f.senders_to_cp_60m"
                return "f.payers_60m"

    # Max amounts
    if "largest" in s or "max" in s or "maximum" in s:
        if "card" in s:
            if w == 120:
                return "f.card_max_120m"
            if w == 30:
                return "f.card_max_30m"
        if ("mfs" in s or "cash-out" in s or "cashout" in s) and w == 45:
            return "f.cash_max_45m"
        if "transfer" in s and w == 60:
            return "f.tr_max_60m"

    # Sums
    if "sum" in s or "total" in s:
        if ("transfer" in s and ("login" in s or "log in" in s)) and w == 60:
            return "f.cust_amt_60m"
        if "never paid" in s or "new payee" in s or "first_seen" in raw_combined or "first seen" in raw_combined:
            if w == 90:
                return "f.out_new_sum_90m"
        if "outgoing" in s or ("transfer" in s and "mfs" in s):
            if w == 30 and ("also counts" in raw_combined or "including" in raw_combined or "current event" in raw_combined):
                return "f.out_sum_30m_inc"
            if w in ALLOWED_WINDOWS_OUT_SUM:
                return f"f.out_sum_{w}m"

    # Counts
    if ("failed" in s or "fail" in s or "unsuccessful" in s or "false" in s or "did not" in s) and ("login" in s or "log in" in s or "logged in" in s):
        if "device" in s and w == 30:
            return "f.dev_fail_30m"
        if w == 25:
            return "f.failed_25m"
        if w in ALLOWED_WINDOWS_FAILED_LOGINS:
            return f"f.failed_logins_{w}m"

    if ("outgoing" in s or ("transfer" in s and "mfs" in s and "card" in s)) and ("10000" not in raw_combined):
        if w == 60:
            return "f.out_cnt_60m"
        if w in ALLOWED_WINDOWS_OUT_COUNT:
            return f"f.out_count_{w}m"

    if ("10000" in raw_combined or "big" in s) and "device" in s and w == 60:
        return "f.dev_big_60m"

    if "bill" in s and w == 20 and "biller" not in s:
        return "f.bills_20m"

    if "mfs" in s or "cash-out" in s or "cashout" in s:
        if w == 60 and "customer" in s:
            return "f.cash_count_60m"
        if w == 10 and "account" in s:
            return "f.cashouts_10m"

    if "card" in s and "card id" not in s and "entry" not in s and "merchant" not in s:
        if ("100" in raw_combined or "small" in s) and w == 10:
            return "f.small_card_10m"
        if w == 5:
            return "f.card_cnt_5m"
        if w == 10:
            return "f.card_count_10m"
        if w == 15:
            return "f.card_txn_15m"
        if w == 30:
            return "f.card_30m"

    # 2. Built-in facts
    if re.search(r"\b(?:available\s+)?balance\b|\bcould\s+still\s+spend\b", s):
        return "account.balance"
    if re.search(r"\bhour\b|\bdhaka\s+hour\b|\bclock\s+in\s+dhaka\b", s):
        return "txn.hour"
    if re.search(r"\bgeo\s+is\s+home\b|\bwhether\b.*\b(?:home|usual)|\bmade\s+(?:in|from)\s+(?:the\s+)?customer(?:'s)?\s+(?:home|usual)", s) or "same as" in full_low:
        return "txn.geo_is_home"
    if re.search(r"\bpercent(?:age)?\s+of\s+(?:the\s+)?(?:customer(?:'s)?\s+)?(?:average\s+)?monthly\s+out", s):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\bwhether\s+the\s+payee\s+is\s+new\b|\bpayee\s+(?:is\s+new|never\s+paid\s+before)\b", s):
        return "counterparty.is_new"
    if re.search(r"\bhow\s+many\s+days\s+ago\b|\bdays\s+(?:ago|since)\b.*\bfirst\s+paid\b", s):
        return "counterparty.first_seen_days"
    if re.search(r"\bconfirmed\s+(?:this\s+payee\s+as\s+a\s+)?fraud(?:ster)?\b", s):
        return "counterparty.confirmed_fraud"
    if re.search(r"\bminutes\b.*\badded\s+(?:this\s+payee\s+)?as\s+a\s+beneficiary\b|\bsince\b.*\bbeneficiary\b", s):
        return "counterparty.mins_since_beneficiary_add"

    # 3. Event fields (event.<path>) - only when no historical window/aggregate applies
    if w is None and "number of" not in s and "different" not in s and "distinct" not in s:
        if re.search(r"\bevent\s+type\b|\btype\s+of\s+(?:the\s+)?event\b", s):
            return "event.type"
        if re.search(r"\b(?:transaction\s+|payment\s+|transfer\s+)?amount\b", s) and "percent" not in s and "%" not in s and "monthly" not in s:
            return "event.amount"
        if re.search(r"\baccount\s*id\b|\bsource\s+account\b|\bcustomer(?:'s)?\s+own\s+account\b", s) and "payee" not in s and "counterparty" not in s and "beneficiary" not in s and "age" not in s:
            return "event.account_id"
        if re.search(r"\bcustomer(?:'s)?\s+segment\b|\bsegment\b", s):
            return "event.customer.segment"
        if re.search(r"\bage\s+band\b|\bcustomer(?:'s)?\s+age\b", s):
            return "event.customer.age_band"
        if re.search(r"\baccount\s+age\b|\bdays\s+since\s+(?:the\s+)?account\s+was\s+opened\b", s):
            return "event.customer.account_age_days"
        if re.search(r"\blast\s+active\s+days\b|\bdays\s+since\s+(?:the\s+)?customer(?:'s)?\s+last\s+activity\b|\bdormant\s+days\b|\binactive\s+for\b", s):
            return "event.customer.last_active_days"
        if re.search(r"\baverage\s+monthly\s+out|\bmonthly\s+average\s+outgoing\b", s) and "percent" not in s and "%" not in s:
            return "event.customer.avg_monthly_out"
        if re.search(r"\bhome[\s_]+(?:geo|city|district)\b|\busual\s+(?:city|district)\b", s):
            return "event.customer.home_geo"
        if re.search(r"\bcustomer(?:'s)?\s+id\b", s):
            return "event.customer.id"
        if re.search(r"\brail\b|\btransfer\s+rail\b", s):
            return "event.rail"
        if re.search(r"\bmemo\b|\bnote\b", s) and "last" not in s and "latest" not in s and "previous" not in s:
            return "event.memo"
        if re.search(r"\b(?:payee|counterparty)(?:'s)?\s+bank\b", s):
            return "event.counterparty.bank"
        if re.search(r"\b(?:payee|counterparty)(?:'s)?\s+name\b", s):
            return "event.counterparty.name"
        if re.search(r"\b(?:payee|counterparty)(?:'s)?\s+account\b", s):
            return "event.counterparty.account_id"
        if re.search(r"\bfirst\s+seen\s+date\b|\bdate\s+(?:this\s+)?customer\s+first\s+paid\b", s):
            return "event.counterparty.first_seen"
        if re.search(r"\bmerchant(?:'s)?\s+category\b|\bwhat\s+the\s+merchant\s+sells\b", s):
            return "event.merchant.category"
        if re.search(r"\bmerchant(?:'s)?\s+country\b", s):
            return "event.merchant.country"
        if re.search(r"\bmerchant(?:'s)?\s+id\b|\bthe\s+merchant\b", s):
            return "event.merchant.id"
        if re.search(r"\bentry\s+mode\b|\bhow\s+the\s+card\s+was\s+used\b", s):
            return "event.entry_mode"
        if re.search(r"\bcard(?:'s)?\s+id\b|\bthe\s+card\b", s):
            return "event.card_id"
        if re.search(r"\bagent(?:'s)?\s+id\b|\bmfs\s+agent\b", s):
            return "event.agent_id"
        if re.search(r"\bbiller\s+category\b|\bkind\s+of\s+bill\b", s):
            return "event.biller_category"
        if re.search(r"\bsource\s+country\b|\bwhere\s+the\s+remittance\s+came\s+from\b", s):
            return "event.source_country"
        if re.search(r"\bsalary\s+source\b|\bwho\s+paid\s+the\s+salary\b", s):
            return "event.source"
        if re.search(r"\bbene(?:ficiary)?\s+bank\b", s):
            return "event.beneficiary.bank"
        if re.search(r"\bbene(?:ficiary)?\s+name\b", s):
            return "event.beneficiary.name"
        if re.search(r"\bbene(?:ficiary)?\s+account\b", s):
            return "event.beneficiary.account_id"
        if re.search(r"\bold\s+device\b|\bdevice\s+before\s+the\s+change\b", s):
            return "event.old_device_id"
        if re.search(r"\bnew\s+device\b|\bdevice\s+after\s+the\s+change\b", s):
            return "event.new_device_id"
        if re.search(r"\breset\s+method\b|\bhow\s+the\s+password\s+was\s+reset\b|\bmethod\b", s):
            return "event.method"
        if re.search(r"\bdevice\s+id\b|\bthe\s+device\s+used\b|\bthe\s+device\b", s):
            return "event.device_id"
        if re.search(r"\b(?:city|district|place|location|geo)\b|\bwhere\s+this\s+event\s+was\s+made\b", s):
            return "event.geo"
        if re.search(r"\bwhether\s+the\s+login\s+(?:worked|succeeded)\b", s):
            return "event.success"
        if re.search(r"\breferenced?\s+seq\b|\bearlier\s+event\s+the\s+verdict\s+is\s+about\b", s):
            return "event.ref_seq"
        if re.search(r"\bverdict\b", s):
            return "event.verdict"

    # Out-of-table concept: NEVER raise 422, treat as missing fact per §1.6 item 5!
    slug = re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:48] or "unknown"
    return f"__UNKNOWN__:{slug}"


def parse_leaf_phrase(raw_leaf: str, quotes: List[str]) -> Dict[str, Any]:
    """Compile a single atomic English clause into a condition leaf AST."""
    leaf_masked = _clean_text(raw_leaf)
    # Remove parenthetical notes (e.g. "(transfers, MFS cash-outs, card payments or bill payments)")
    no_paren = _PAREN_RE.sub(" ", leaf_masked)
    no_paren = _clean_text(no_paren)
    low = no_paren.lower()

    # 0. Exact enum / shorthand phrases
    for phrase, (fact_name, enum_val) in sorted(ENUM_PHRASES.items(), key=lambda x: len(x[0]), reverse=True):
        if low == phrase or re.fullmatch(rf"(?:the\s+|this\s+)?(?:event|transfer|customer|payment)\s+(?:is\s+|was\s+)?{re.escape(phrase)}", low):
            return {"fact": fact_name, "op": "eq", "value": enum_val}

    # Night 0 / natural shorthands (skip if an explicit operator phrase is present!):
    has_explicit_op = bool(
        re.search(
            r"\b(?:equals|is\s+equal\s+to|is\s+not\s+equal\s+to|is\s+something\s+other\s+than|is\s+(?:one|none)\s+of|is\s+missing)\b",
            low,
        )
    )
    if not has_explicit_op:
        # "it's a transfer to a payee they have never paid before"
        if re.search(r"\btransfer\b.*\bpayee\b.*\bnever\s+paid\s+before\b", low):
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}
        if re.search(r"\bpayee\b.*\bnever\s+paid\s+before\b|\bpayee\s+is\s+new\b", low):
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}
        if re.search(r"\bconfirmed\b.*\bfraud(?:ster)?\b", low):
            return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}
    if re.fullmatch(r"(?:it'?s\s+a|it\s+is\s+a|the\s+event\s+is\s+a)?\s*(login|device change|sim swap|password reset|beneficiary add|transfer|mfs cash-?out|card payment|bill payment|salary credit|incoming remittance|analyst verdict)", low):
        m_et = re.search(r"(login|device change|sim swap|password reset|beneficiary add|transfer|mfs cash-?out|card payment|bill payment|salary credit|incoming remittance|analyst verdict)$", low)
        assert m_et is not None
        return {"fact": "event.type", "op": "eq", "value": PLAIN_EVENT_TYPE_MAP[m_et.group(1)]}
    if re.fullmatch(r"(?:the\s+|a\s+|an\s+)?customer(?:\s+is(?:\s+an?)?)?\s+(student|salaried|business|elderly|expat_family|expat family|general)(?:\s+customers?)?", low):
        seg = re.search(r"(student|salaried|business|elderly|expat_family|expat family|general)(?:\s+customers?)?$", low).group(1)  # type: ignore[union-attr]
        return {"fact": "event.customer.segment", "op": "eq", "value": PLAIN_ENUM_VALUE_MAP[seg]}
    if re.fullmatch(r"(?:the\s+|a\s+)?customer(?:\s+is)?\s+aged\s+(18-25|26-35|36-45|46-59|60\+|60 or more)", low):
        ab = low.split("aged ")[1].strip()
        val = "60+" if ab == "60 or more" else ab
        return {"fact": "event.customer.age_band", "op": "eq", "value": val}
    if re.search(r"\bmade\s+(?:in|from)\s+(?:the\s+)?customer(?:'s)?\s+(?:home|usual)\s+(?:city|district|geo)\b", low) and "whether" not in low:
        return {"fact": "txn.geo_is_home", "op": "eq", "value": True}
    if re.search(r"\blogin\s+(?:failed|did\s+not\s+work)\b", low) and "times" not in low and "minutes" not in low:
        return {"fact": "event.success", "op": "eq", "value": False}
    if re.search(r"\blogin\s+(?:succeeded|worked)\b", low) and "times" not in low and "minutes" not in low:
        return {"fact": "event.success", "op": "eq", "value": True}

    # Extract time window early (before numeric threshold matching) so "in the 45 minutes before" doesn't collide
    window = _extract_window_minutes(low)

    # 1. is_missing
    m_miss = re.match(r"^(.*?)\s+(?:is\s+missing\s+or\s+null|is\s+missing)\s*$", low)
    if m_miss:
        fact = _match_feature_or_fact_subject(m_miss.group(1), window, low, leaf_masked.lower())
        return {"fact": fact, "op": "is_missing", "value": None}

    # 2. contains_any
    m_ca = re.match(r"^(.*?)\s+contains\s+any\s+of(?:\s+these,?\s*ignoring\s+case\s*:?|\s+an\s+empty\s+list.*?:?)\s*(.*)$", no_paren, flags=re.IGNORECASE)
    if m_ca:
        fact = _match_feature_or_fact_subject(m_ca.group(1).lower(), window, low, leaf_masked.lower())
        vals = _extract_list_values(m_ca.group(2), quotes)
        return {"fact": fact, "op": "contains_any", "value": [str(v) for v in vals]}

    # 3. in / not_in
    m_in = re.match(r"^(.*?)\s+(?:is\s+(one|none)\s+of(?:\s+these)?\s*:?\s*)(.*)$", no_paren, flags=re.IGNORECASE)
    if m_in:
        fact = _match_feature_or_fact_subject(m_in.group(1).lower(), window, low, leaf_masked.lower())
        op = "in" if m_in.group(2).lower() == "one" else "not_in"
        vals = _extract_list_values(m_in.group(3), quotes)
        return {"fact": fact, "op": op, "value": vals}

    # 4. neq
    m_neq = re.match(r"^(.*?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal)\s+(.*)$", no_paren, flags=re.IGNORECASE)
    if m_neq:
        fact = _match_feature_or_fact_subject(m_neq.group(1).lower(), window, low, leaf_masked.lower())
        val = _extract_value_token(m_neq.group(2), quotes)
        return {"fact": fact, "op": "neq", "value": val}

    # 5. Embedded-count / embedded-ago patterns (e.g. "failed to log in 2 or more times in the 45 minutes before this event",
    #    "SIM was swapped 60 minutes ago or less", "already made at least 1 outgoing payment in the 10 minutes before this one")
    # Also standard comparisons: "<subj> is at least X", "<subj> is X or more", etc.
    # Strip trailing time-window phrase before checking trailing boundary words so "in the 45 minutes before..." doesn't block!
    without_window = re.sub(
        r"\s+(?:in|during)\s+the\s+(?:last\s+|past\s+)?\d+\s+minutes?(?:\s+before\s+(?:this\s+(?:event|one)|now))?\s*$",
        "",
        no_paren,
        flags=re.IGNORECASE,
    ).strip()
    ww_low = without_window.lower()

    # Check boundary operators:
    # gte: "X [units] or more" | "at least X [units]"
    # lte: "X [units] or less" | "no more than X [units]"
    # gt:  "more than X [units]"
    # lt:  "less than X [units]"
    unit_opt = r"(?:\s+(?:taka|minutes?\s+ago|minutes?|days?\s+ago|days?|times?|percent|%))?"
    boundary_patterns: List[Tuple[str, str]] = [
        ("gte", rf"(-?\d+){unit_opt}\s+or\s+more"),
        ("gte", rf"at\s+least\s+(-?\d+){unit_opt}"),
        ("lte", rf"(-?\d+){unit_opt}\s+or\s+less"),
        ("lte", rf"no\s+more\s+than\s+(-?\d+){unit_opt}"),
        ("gt", rf"more\s+than\s+(-?\d+){unit_opt}"),
        ("lt", rf"less\s+than\s+(-?\d+){unit_opt}"),
    ]

    # Select the rightmost boundary match so inner filter predicates like
    # "whose amount is at least 10000 in the 60 minutes before this event is 2 or more"
    # always match the outer comparison ("2 or more") rather than the inner predicate ("at least 10000").
    best_match: Optional[Tuple[int, str, re.Match[str]]] = None
    for op_name, pat in boundary_patterns:
        for m_b in re.finditer(rf"(?:^|\s){pat}", without_window, flags=re.IGNORECASE):
            pos = m_b.start(1)
            if best_match is None or pos > best_match[0]:
                best_match = (pos, op_name, m_b)

    if best_match is not None:
        _, op_name, m_b = best_match
        before_part = without_window[: m_b.start()].strip()
        num_val = int(m_b.group(1))
        after_part = without_window[m_b.end() :].strip()
        subj_combined = _clean_text(f"{before_part} {after_part}".lower())
        subj_combined = re.sub(r"\b(?:is|was|are|were|has|have)\s*$", "", subj_combined).strip()
        fact = _match_feature_or_fact_subject(subj_combined, window, low, leaf_masked.lower())
        return {"fact": fact, "op": op_name, "value": num_val}

    # 6. Explicit equality: prioritize 'equals' / 'is equal to' over bare 'is' so subjects
    # like "whether the payee is new equals the number 1" split at 'equals', not inner 'is'.
    m_eq = re.match(r"^(.*)\s+(?:equals|is\s+equal\s+to)\s+(.*)$", no_paren, flags=re.IGNORECASE)
    if not m_eq:
        m_eq = re.match(r"^(.*)\s+is\s+(.*)$", no_paren, flags=re.IGNORECASE)
    if m_eq:
        subj = _clean_text(m_eq.group(1).lower())
        val_raw = _clean_text(m_eq.group(2))
        fact = _match_feature_or_fact_subject(subj, window, low, leaf_masked.lower())
        val = _extract_value_token(val_raw, quotes)
        return {"fact": fact, "op": "eq", "value": val}

    # If the whole clause looks like a plain unknown predicate without recognized operator, fail compilation
    raise CompilationError(f"Cannot parse leaf condition: {raw_leaf}")


# ======================================================================
# Recursive-descent logical group parser (all / any / not)
# ======================================================================

_LIST_ITEM_PAT = (
    r"(?:__Q\d+__|true|false|null|-?\d+"
    r"|(?:the\s+)?(?:number|string)\s+(?:-?\d+|__Q\d+__)"
    r"|NPSB|BEFTN|RTGS|INTERNAL|ONLINE|POS|FRAUD|LEGIT"
    r"|STUDENT|SALARIED|BUSINESS|ELDERLY|EXPAT_FAMILY|GENERAL"
    r"|18-25|26-35|36-45|46-59|60\+)"
)
_LIST_TAIL_PAT = (
    rf"(?:an\s+empty\s+list(?:\s+of\s+values)?(?:,\s*which\s+is\s+(?:never|always)\s+true)?"
    rf"|{_LIST_ITEM_PAT}(?:\s*,\s*(?:(?:or|and)\s+)?{_LIST_ITEM_PAT}|\s+(?:or|and)\s+{_LIST_ITEM_PAT})*)"
)


def _mask_protected_spans(scan: str, chars: List[str]) -> str:
    """Mask operator-internal 'or', noun-list 'or', and list tails without consuming following clauses."""
    for op_pat in (
        r"\bor\s+more\b",
        r"\bor\s+less\b",
        r"\bor\s+null\b",
        r"\btransfers?\s+or\s+mfs\s+cash-?outs?\b",
        r"\btransfers?\s+or\s+logins?\b",
        r"\blogins?\s+or\s+transfers?\b",
        r"\btransfers?,\s*mfs\s+cash-?outs?,\s*card\s+payments?\s+or\s+bill\s+payments?\b",
        r"\bcard\s+payments?\s+or\s+bill\s+payments?\b",
        r"\bcity\s+or\s+district\b",
        rf"\bis\s+(?:one|none)\s+of(?:\s+these)?\s*:?\s*{_LIST_TAIL_PAT}",
        rf"\bcontains\s+any\s+of(?:\s+these,?\s*ignoring\s+case\s*:?|\s+an\s+empty\s+list[^,;]*)\s*{_LIST_TAIL_PAT}?",
    ):
        for m in re.finditer(op_pat, scan, flags=re.IGNORECASE):
            for k in range(m.start(), m.end()):
                chars[k] = "_"
    return "".join(chars)


def _find_top_level_splits(s: str, sep_word: str) -> List[str]:
    """
    Split `s` on logical `sep_word` ('and' or 'or') at parenthesis depth 0,
    while respecting nested 'both...and...', 'either...or...', list tails,
    and operator phrases ('or more', 'or less', 'or null', 'missing or null').
    """
    # Protect parentheticals and operator-internal 'or'
    protected = list(s)
    paren_depth = 0
    for i, ch in enumerate(protected):
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif paren_depth > 0:
            protected[i] = "_"
    masked_s = "".join(protected)
    scan = _mask_protected_spans(masked_s, protected)

    tokens_positions: List[Tuple[int, int]] = []
    # Track depth of explicit 'both'/'either' pairs so inner 'and'/'or' stays inside them
    depth = 0
    idx = 0
    lower_scan = scan.lower()
    word_re = re.compile(r"\b(?:both|either|and|or)\b")
    for m in word_re.finditer(lower_scan):
        w = m.group(0)
        if w in ("both", "either"):
            # Skip "both of those"
            after = lower_scan[m.end() : m.end() + 10]
            if w == "both" and after.lstrip().startswith("of "):
                continue
            depth += 1
        elif w in ("and", "or"):
            if depth > 0:
                depth -= 1
            elif w == sep_word:
                tokens_positions.append((m.start(), m.end()))

    if not tokens_positions:
        return [s]

    parts: List[str] = []
    last = 0
    for start, end in tokens_positions:
        seg = s[last:start].strip().rstrip(",").strip()
        if seg:
            parts.append(seg)
        last = end
    tail = s[last:].strip().lstrip(",").strip()
    if tail:
        parts.append(tail)
    return parts


def parse_condition_text(text: str, quotes: List[str]) -> Dict[str, Any]:
    """Parse a full §1.7 condition string into an AST dict (all/any/not/leaf)."""
    s = _clean_text(text)
    if not s:
        raise CompilationError("Empty condition clause")

    # Strip leading discourse connectors like "on top of both of those"
    s = re.sub(r"^(?:on\s+top\s+of\s+(?:both\s+of\s+those|that),?\s*)+", "", s, flags=re.IGNORECASE).strip()

    low = s.lower()

    # Explicit group headers starting at the beginning of the clause:
    # "all of these: ...", "any one of these: ...", "three things come together: ..."
    m_all_hdr = re.match(
        r"^(?:all\s+of\s+(?:these|the\s+following)|(?:two|three|four|five|six|\d+)\s+things(?:\s+come\s+together)?(?:\s+hold)?)\s*:\s*(.*)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_all_hdr:
        body = m_all_hdr.group(1).strip()
        items = _split_colon_list(body, "and")
        return {"all": [parse_condition_text(p, quotes) for p in items]}

    m_any_hdr = re.match(
        r"^(?:any(?:\s+one)?\s+of\s+(?:these|the\s+following)|at\s+least\s+one\s+of\s+(?:these|the\s+following))\s*:\s*(.*)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_any_hdr:
        body = m_any_hdr.group(1).strip()
        items = _split_colon_list(body, "or")
        return {"any": [parse_condition_text(p, quotes) for p in items]}

    # Top-level multi-clause 'and' split (at depth 0)
    and_parts = _find_top_level_splits(s, "and")
    if len(and_parts) > 1:
        return {"all": [parse_condition_text(p, quotes) for p in and_parts]}

    # Top-level multi-clause 'or' split (at depth 0)
    or_parts = _find_top_level_splits(s, "or")
    if len(or_parts) > 1:
        return {"any": [parse_condition_text(p, quotes) for p in or_parts]}

    # Empty list of conditions (§1.7) - checked after top-level splits
    if "empty list of conditions" in low:
        if "all of" in low or "always true" in low:
            return {"all": []}
        if "any" in low or "one of" in low or "never true" in low:
            return {"any": []}

    # Explicit 'it is not the case that ...'
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.*)$", s, flags=re.IGNORECASE)
    if m_not:
        return {"not": parse_condition_text(m_not.group(1), quotes)}

    # Explicit 'both X and Y'
    if re.match(r"^both\s+(?!of\b)", s, flags=re.IGNORECASE):
        inner = re.sub(r"^both\s+", "", s, flags=re.IGNORECASE).strip()
        sub = _find_top_level_splits(inner, "and")
        if len(sub) < 2:
            raise CompilationError(f"Malformed 'both ... and ...': {s}")
        return {"all": [parse_condition_text(p, quotes) for p in sub]}

    # Explicit 'either X or Y'
    if re.match(r"^either\s+", s, flags=re.IGNORECASE):
        inner = re.sub(r"^either\s+", "", s, flags=re.IGNORECASE).strip()
        sub = _find_top_level_splits(inner, "or")
        if len(sub) < 2:
            raise CompilationError(f"Malformed 'either ... or ...': {s}")
        return {"any": [parse_condition_text(p, quotes) for p in sub]}

    return parse_leaf_phrase(s, quotes)


def _split_colon_list(body: str, default_conj: str) -> List[str]:
    """Split a colon-introduced list like 'A, B, and C' respecting nested groups & parentheses."""
    # First protect parentheses, lists, operator 'or's, and nested 'either...or...' / 'both...and...'
    chars = list(body)
    pdepth = 0
    for i, c in enumerate(chars):
        if c == "(":
            pdepth += 1
        elif c == ")" and pdepth > 0:
            pdepth -= 1
        elif pdepth > 0:
            chars[i] = "_"
    scan = "".join(chars)

    scan = _mask_protected_spans("".join(chars), chars)

    # Split at top-level commas (outside nested both/either)
    split_spans: List[Tuple[int, int]] = []
    depth = 0
    i = 0
    low = scan.lower()
    while i < len(scan):
        m_kw = re.match(r"\b(?:both|either|and|or)\b", low[i:])
        if m_kw:
            w = m_kw.group(0)
            if w in ("both", "either") and not (w == "both" and low[i + m_kw.end() :].lstrip().startswith("of ")):
                depth += 1
            elif w in ("and", "or"):
                if depth > 0:
                    depth -= 1
                elif w == default_conj:
                    # Also consume preceding comma if any
                    split_spans.append((i, i + len(w)))
            i += len(w)
            continue
        if scan[i] == "," and depth == 0:
            # Check if ", and " or ", or " follows immediately
            m_after = re.match(rf",\s*(?:{default_conj}\b\s*)?", low[i:])
            assert m_after is not None
            split_spans.append((i, i + m_after.end()))
            i += m_after.end()
            continue
        i += 1

    if not split_spans:
        return [body]

    parts: List[str] = []
    last = 0
    for st, en in split_spans:
        chunk = body[last:st].strip(" ,")
        if chunk:
            parts.append(chunk)
        last = en
    tail = body[last:].strip(" ,")
    if tail:
        parts.append(tail)
    return parts
