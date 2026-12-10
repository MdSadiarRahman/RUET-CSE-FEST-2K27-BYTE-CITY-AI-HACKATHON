from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Dict, FrozenSet, Iterable, Optional, Set, Tuple

from app.db.storage import ProcessedEventRecord, SessionState, ts_to_epoch_seconds
from app.engine.ledger import dhaka_hour_int
from app.schemas.events import MONEY_OUT_TYPES

OUT_TYPES: FrozenSet[str] = MONEY_OUT_TYPES

BUILTIN_FACT_KEYWORDS: FrozenSet[str] = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})


def get_by_dotted_path(obj: Dict[str, Any], dotted_path: str) -> Any:
    """Resolve dotted field path on an event dict; array indexing returns None."""
    cur: Any = obj
    for part in dotted_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _key_equal(a: Any, b: Any) -> bool:
    """Type-strict equality for shared-key matching."""
    return type(a) is type(b) and a == b


def _type_tagged(val: Any) -> Tuple[type, Any]:
    """Tag value by type so distinct checks treat different JSON types as distinct."""
    return (type(val), val)


def compute_builtin_fact(
    name: str,
    event: Dict[str, Any],
    session: SessionState,
) -> Any:
    """Compute one official built-in fact for the current event."""
    etype = event.get("type")

    if name == "account.balance":
        if etype not in MONEY_OUT_TYPES:
            return None
        acc = session.accounts.get(event.get("account_id", ""))
        return acc.balance if acc is not None else None

    if name == "txn.hour":
        if etype not in MONEY_OUT_TYPES:
            return None
        return dhaka_hour_int(event["ts"])

    if name == "txn.geo_is_home":
        if etype not in MONEY_OUT_TYPES:
            return None
        geo = event.get("geo")
        if geo is None:
            return None
        home_geo = get_by_dotted_path(event, "customer.home_geo")
        if home_geo is None:
            return None
        return _key_equal(geo, home_geo)

    if name == "txn.amount_pct_of_monthly_avg":
        if etype not in MONEY_OUT_TYPES:
            return None
        amount = event.get("amount")
        avg = get_by_dotted_path(event, "customer.avg_monthly_out")
        if type(amount) is not int or type(avg) is not int:
            return None
        return (amount * 100) // max(1, avg)

    if name == "counterparty.is_new":
        if etype != "TRANSFER":
            return None
        cp = event.get("counterparty")
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return None
        return cp["first_seen"] is None

    if name == "counterparty.first_seen_days":
        if etype != "TRANSFER":
            return None
        first_seen = get_by_dotted_path(event, "counterparty.first_seen")
        if first_seen is None:
            return None
        cur_date = date.fromisoformat(event["ts"][:10])
        fs_date = date.fromisoformat(first_seen)
        return (cur_date - fs_date).days

    if name == "counterparty.confirmed_fraud":
        if etype != "TRANSFER":
            return None
        cp_acc = get_by_dotted_path(event, "counterparty.account_id")
        if cp_acc is None:
            return None
        return cp_acc in session.confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if etype != "TRANSFER":
            return None
        cust_id = get_by_dotted_path(event, "customer.id")
        cp_acc = get_by_dotted_path(event, "counterparty.account_id")
        if cust_id is None or cp_acc is None:
            return None
        cur_epoch = ts_to_epoch_seconds(event["ts"])
        for rec in reversed(session.history):
            if rec.event_type != "BENEFICIARY_ADD":
                continue
            p = rec.payload
            if (
                _key_equal(get_by_dotted_path(p, "customer.id"), cust_id)
                and _key_equal(get_by_dotted_path(p, "beneficiary.account_id"), cp_acc)
            ):
                return (cur_epoch - rec.ts_epoch_s) // 60
        return None

    return None


@dataclass(frozen=True)
class FeatureSpec:
    """Declarative specification for one f.* historical feature."""

    kind: str  # count | sum | max | distinct_count | mins_since | latest_field
    event_types: FrozenSet[str]
    key_path: str  # dotted path on event (without 'event.')
    window_minutes: Optional[int] = None
    include_current: bool = False
    value_path: Optional[str] = None
    predicate: Optional[Callable[[Dict[str, Any]], bool]] = None
    default_if_none: Any = None  # 0 or None


def _is_failed_login(p: Dict[str, Any]) -> bool:
    return p.get("success") is False


def _is_success_login(p: Dict[str, Any]) -> bool:
    return p.get("success") is True


def _is_big_amount(p: Dict[str, Any]) -> bool:
    amt = p.get("amount")
    return type(amt) is int and amt >= 10000


def _is_small_card_amount(p: Dict[str, Any]) -> bool:
    amt = p.get("amount")
    return type(amt) is int and amt <= 100


def _is_new_counterparty(p: Dict[str, Any]) -> bool:
    cp = p.get("counterparty")
    return isinstance(cp, dict) and cp.get("first_seen") is None


def _build_feature_registry() -> Dict[str, FeatureSpec]:
    reg: Dict[str, FeatureSpec] = {
        "f.agents_90m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"MFS_CASHOUT"}),
            key_path="account_id",
            window_minutes=90,
            include_current=True,
            value_path="agent_id",
            default_if_none=0,
        ),
        "f.bills_20m": FeatureSpec(
            kind="count",
            event_types=frozenset({"BILL_PAY"}),
            key_path="account_id",
            window_minutes=20,
            default_if_none=0,
        ),
        "f.card_30m": FeatureSpec(
            kind="count",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=30,
            default_if_none=0,
        ),
        "f.card_cnt_5m": FeatureSpec(
            kind="count",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=5,
            default_if_none=0,
        ),
        "f.card_count_10m": FeatureSpec(
            kind="count",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=10,
            default_if_none=0,
        ),
        "f.card_max_120m": FeatureSpec(
            kind="max",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=120,
            include_current=True,
            value_path="amount",
            default_if_none=None,
        ),
        "f.card_max_30m": FeatureSpec(
            kind="max",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=30,
            value_path="amount",
            default_if_none=None,
        ),
        "f.card_txn_15m": FeatureSpec(
            kind="count",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=15,
            default_if_none=0,
        ),
        "f.cash_count_60m": FeatureSpec(
            kind="count",
            event_types=frozenset({"MFS_CASHOUT"}),
            key_path="customer.id",
            window_minutes=60,
            default_if_none=0,
        ),
        "f.cash_max_45m": FeatureSpec(
            kind="max",
            event_types=frozenset({"MFS_CASHOUT"}),
            key_path="account_id",
            window_minutes=45,
            value_path="amount",
            default_if_none=None,
        ),
        "f.cashouts_10m": FeatureSpec(
            kind="count",
            event_types=frozenset({"MFS_CASHOUT"}),
            key_path="account_id",
            window_minutes=10,
            default_if_none=0,
        ),
        "f.cp_senders_30m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"TRANSFER"}),
            key_path="counterparty.account_id",
            window_minutes=30,
            include_current=True,
            value_path="account_id",
            default_if_none=0,
        ),
        "f.cust_amt_60m": FeatureSpec(
            kind="sum",
            event_types=frozenset({"TRANSFER", "LOGIN"}),
            key_path="customer.id",
            window_minutes=60,
            value_path="amount",
            default_if_none=0,
        ),
        "f.dev_big_60m": FeatureSpec(
            kind="count",
            event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
            key_path="device_id",
            window_minutes=60,
            predicate=_is_big_amount,
            default_if_none=0,
        ),
        "f.dev_fail_30m": FeatureSpec(
            kind="count",
            event_types=frozenset({"LOGIN"}),
            key_path="device_id",
            window_minutes=30,
            predicate=_is_failed_login,
            default_if_none=0,
        ),
        "f.dev_people_60m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"LOGIN", "TRANSFER"}),
            key_path="device_id",
            window_minutes=60,
            value_path="customer.id",
            default_if_none=0,
        ),
        "f.devices_60m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"LOGIN"}),
            key_path="customer.id",
            window_minutes=60,
            value_path="device_id",
            default_if_none=0,
        ),
        "f.failed_25m": FeatureSpec(
            kind="count",
            event_types=frozenset({"LOGIN"}),
            key_path="customer.id",
            window_minutes=25,
            predicate=_is_failed_login,
            default_if_none=0,
        ),
        "f.last_memo": FeatureSpec(
            kind="latest_field",
            event_types=frozenset({"TRANSFER"}),
            key_path="account_id",
            value_path="memo",
            default_if_none=None,
        ),
        "f.last_out_memo": FeatureSpec(
            kind="latest_field",
            event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
            key_path="account_id",
            value_path="memo",
            default_if_none=None,
        ),
        "f.last_reset_method": FeatureSpec(
            kind="latest_field",
            event_types=frozenset({"PASSWORD_RESET"}),
            key_path="customer.id",
            value_path="method",
            default_if_none=None,
        ),
        "f.mins_since_device_change": FeatureSpec(
            kind="mins_since",
            event_types=frozenset({"DEVICE_CHANGE"}),
            key_path="customer.id",
            default_if_none=None,
        ),
        "f.mins_since_fail": FeatureSpec(
            kind="mins_since",
            event_types=frozenset({"LOGIN"}),
            key_path="customer.id",
            predicate=_is_failed_login,
            default_if_none=None,
        ),
        "f.mins_since_login": FeatureSpec(
            kind="mins_since",
            event_types=frozenset({"LOGIN"}),
            key_path="customer.id",
            predicate=_is_success_login,
            default_if_none=None,
        ),
        "f.mins_since_out": FeatureSpec(
            kind="mins_since",
            event_types=OUT_TYPES,
            key_path="account_id",
            default_if_none=None,
        ),
        "f.mins_since_reset": FeatureSpec(
            kind="mins_since",
            event_types=frozenset({"PASSWORD_RESET"}),
            key_path="customer.id",
            default_if_none=None,
        ),
        "f.mins_since_sim_swap": FeatureSpec(
            kind="mins_since",
            event_types=frozenset({"SIM_SWAP"}),
            key_path="customer.id",
            default_if_none=None,
        ),
        "f.new_device": FeatureSpec(
            kind="latest_field",
            event_types=frozenset({"DEVICE_CHANGE"}),
            key_path="customer.id",
            value_path="new_device_id",
            default_if_none=None,
        ),
        "f.out_cnt_60m": FeatureSpec(
            kind="count",
            event_types=OUT_TYPES,
            key_path="account_id",
            window_minutes=60,
            default_if_none=0,
        ),
        "f.out_new_sum_90m": FeatureSpec(
            kind="sum",
            event_types=frozenset({"TRANSFER"}),
            key_path="account_id",
            window_minutes=90,
            value_path="amount",
            predicate=_is_new_counterparty,
            default_if_none=0,
        ),
        "f.out_sum_30m_inc": FeatureSpec(
            kind="sum",
            event_types=OUT_TYPES,
            key_path="account_id",
            window_minutes=30,
            include_current=True,
            value_path="amount",
            default_if_none=0,
        ),
        "f.payers_60m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"TRANSFER"}),
            key_path="counterparty.account_id",
            window_minutes=60,
            value_path="account_id",
            default_if_none=0,
        ),
        "f.senders_15m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"TRANSFER"}),
            key_path="counterparty.account_id",
            window_minutes=15,
            include_current=True,
            value_path="account_id",
            default_if_none=0,
        ),
        "f.senders_to_cp_60m": FeatureSpec(
            kind="distinct_count",
            event_types=frozenset({"TRANSFER"}),
            key_path="counterparty.account_id",
            window_minutes=60,
            include_current=True,
            value_path="account_id",
            default_if_none=0,
        ),
        "f.small_card_10m": FeatureSpec(
            kind="count",
            event_types=frozenset({"CARD_TXN"}),
            key_path="card_id",
            window_minutes=10,
            predicate=_is_small_card_amount,
            default_if_none=0,
        ),
        "f.tr_max_60m": FeatureSpec(
            kind="max",
            event_types=frozenset({"TRANSFER"}),
            key_path="account_id",
            window_minutes=60,
            value_path="amount",
            default_if_none=None,
        ),
    }

    for n in (20, 30, 45, 60):
        reg[f"f.failed_logins_{n}m"] = FeatureSpec(
            kind="count",
            event_types=frozenset({"LOGIN"}),
            key_path="customer.id",
            window_minutes=n,
            predicate=_is_failed_login,
            default_if_none=0,
        )

    for n in (10, 15, 20, 25, 30):
        reg[f"f.out_count_{n}m"] = FeatureSpec(
            kind="count",
            event_types=OUT_TYPES,
            key_path="account_id",
            window_minutes=n,
            default_if_none=0,
        )

    for n in (15, 30, 60, 90):
        reg[f"f.out_sum_{n}m"] = FeatureSpec(
            kind="sum",
            event_types=OUT_TYPES,
            key_path="account_id",
            window_minutes=n,
            value_path="amount",
            default_if_none=0,
        )

    return reg


FEATURE_REGISTRY: Dict[str, FeatureSpec] = _build_feature_registry()
FEATURE_KEYWORDS: FrozenSet[str] = frozenset(FEATURE_REGISTRY.keys())
ALL_NON_EVENT_KEYWORDS: FrozenSet[str] = BUILTIN_FACT_KEYWORDS | FEATURE_KEYWORDS


def _iter_matching_events(
    spec: FeatureSpec,
    event: Dict[str, Any],
    cur_epoch: int,
    session: SessionState,
    cur_key: Any,
) -> Iterable[Tuple[int, Dict[str, Any]]]:
    """Yield (ts_epoch_s, payload) in seq order matching type, key, predicate, and window."""
    min_epoch: Optional[int] = (
        cur_epoch - spec.window_minutes * 60
        if spec.window_minutes is not None
        else None
    )

    for rec in session.history:
        if rec.event_type not in spec.event_types:
            continue
        if min_epoch is not None and not (min_epoch <= rec.ts_epoch_s <= cur_epoch):
            continue
        past_key = get_by_dotted_path(rec.payload, spec.key_path)
        if past_key is None or not _key_equal(past_key, cur_key):
            continue
        if spec.predicate is not None and not spec.predicate(rec.payload):
            continue
        yield rec.ts_epoch_s, rec.payload

    if spec.include_current and event.get("type") in spec.event_types:
        if spec.predicate is None or spec.predicate(event):
            yield cur_epoch, event


def compute_feature(
    name: str,
    event: Dict[str, Any],
    session: SessionState,
) -> Any:
    """Compute one official f.* feature for the current event."""
    spec = FEATURE_REGISTRY.get(name)
    if spec is None:
        return None

    # Rule Language §1.6 item 3: missing if current event has no value at feature's key
    cur_key = get_by_dotted_path(event, spec.key_path)
    if cur_key is None:
        return None

    cur_epoch = ts_to_epoch_seconds(event["ts"])

    if spec.kind in ("mins_since", "latest_field"):
        # Latest earlier event (current event never included in mins_since/latest_field)
        for rec in reversed(session.history):
            if rec.event_type not in spec.event_types:
                continue
            past_key = get_by_dotted_path(rec.payload, spec.key_path)
            if past_key is None or not _key_equal(past_key, cur_key):
                continue
            if spec.predicate is not None and not spec.predicate(rec.payload):
                continue
            if spec.kind == "mins_since":
                return (cur_epoch - rec.ts_epoch_s) // 60
            assert spec.value_path is not None
            return get_by_dotted_path(rec.payload, spec.value_path)
        return spec.default_if_none

    matches = _iter_matching_events(spec, event, cur_epoch, session, cur_key)

    if spec.kind == "count":
        return sum(1 for _ in matches)

    if spec.kind == "sum":
        assert spec.value_path is not None
        total = 0
        for _, payload in matches:
            v = get_by_dotted_path(payload, spec.value_path)
            if type(v) is int:
                total += v
        return total

    if spec.kind == "max":
        assert spec.value_path is not None
        best: Optional[int] = None
        for _, payload in matches:
            v = get_by_dotted_path(payload, spec.value_path)
            if type(v) is int and (best is None or v > best):
                best = v
        return best

    if spec.kind == "distinct_count":
        assert spec.value_path is not None
        seen: Set[Tuple[type, Any]] = set()
        for _, payload in matches:
            v = get_by_dotted_path(payload, spec.value_path)
            if v is not None:
                seen.add(_type_tagged(v))
        return len(seen)

    return None


def resolve_fact_value(
    keyword: str,
    event: Dict[str, Any],
    session: SessionState,
    cache: Optional[Dict[str, Any]] = None,
) -> Any:
    """Resolve any event.*, built-in, or f.* keyword (or None for unknown)."""
    if cache is not None and keyword in cache:
        return cache[keyword]

    if keyword.startswith("event."):
        val = get_by_dotted_path(event, keyword[6:])
    elif keyword in BUILTIN_FACT_KEYWORDS:
        val = compute_builtin_fact(keyword, event, session)
    elif keyword in FEATURE_REGISTRY:
        val = compute_feature(keyword, event, session)
    else:
        val = None

    if cache is not None:
        cache[keyword] = val
    return val


def compute_response_facts(
    referenced_keywords: Iterable[str],
    event: Dict[str, Any],
    session: SessionState,
    cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build the exact response `facts` dictionary:
    Every built-in fact and official f.* feature read by enabled rules,
    excluding event.* fields and unknown/out-of-table names.
    """
    out: Dict[str, Any] = {}
    for kw in referenced_keywords:
        if kw in ALL_NON_EVENT_KEYWORDS:
            out[kw] = resolve_fact_value(kw, event, session, cache)
    return out
