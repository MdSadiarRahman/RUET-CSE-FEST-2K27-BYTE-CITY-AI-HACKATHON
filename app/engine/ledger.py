from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from app.db.storage import HoldRecord, SessionState


def dhaka_hour_bucket(ts: str) -> str:
    """Return YYYY-MM-DDTHH bucket in Dhaka time (+06:00)."""
    return ts[:13]


def dhaka_hour_int(ts: str) -> int:
    """Return integer hour 0-23 in Dhaka time (+06:00)."""
    return int(ts[11:13])


@dataclass
class LedgerMutation:
    """Tracks exact state mutations for atomic persistence."""

    updated_accounts: List[str] = field(default_factory=list)
    upsert_hold: Optional[HoldRecord] = None
    updated_hour_bucket: Optional[str] = None
    added_fraud_payee: Optional[str] = None

    def mark_account(self, account_id: str) -> None:
        if account_id not in self.updated_accounts:
            self.updated_accounts.append(account_id)


def apply_money_in(
    session: SessionState,
    account_id: str,
    amount: int,
) -> Tuple[int, LedgerMutation]:
    """Credit incoming salary or remittance regardless of frozen status."""
    acc = session.accounts[account_id]
    acc.balance += amount
    mut = LedgerMutation()
    mut.mark_account(account_id)
    return acc.balance, mut


def check_hold_capacity_available(session: SessionState, ts: str) -> Tuple[bool, str]:
    """Check if analyst capacity remains for the event's Dhaka hour."""
    bucket = dhaka_hour_bucket(ts)
    used = session.hold_capacity_used.get(bucket, 0)
    return used < session.hold_capacity_per_hour, bucket


def consume_hold_capacity(session: SessionState, bucket: str, mut: LedgerMutation) -> None:
    """Consume one analyst hold slot in the Dhaka hour (never refunded)."""
    session.hold_capacity_used[bucket] = session.hold_capacity_used.get(bucket, 0) + 1
    mut.updated_hour_bucket = bucket


def apply_money_out_effect(
    session: SessionState,
    event: Dict[str, Any],
    final_decision: str,
    freeze_account: bool,
    mut: LedgerMutation,
) -> Tuple[int, List[Dict[str, str]]]:
    """Apply Step 6 (freeze) and Step 7 (debit/hold/internal credit)."""
    account_id = event["account_id"]
    amount = event["amount"]
    seq = event["seq"]
    acc = session.accounts[account_id]

    actions: List[Dict[str, str]] = []
    if final_decision == "DECLINE" and freeze_account:
        acc.frozen = True
        actions = [{"type": "FREEZE", "account_id": account_id}]
        mut.mark_account(account_id)

    receiver_id: Optional[str] = None
    if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
        receiver_id = event["counterparty"]["account_id"]

    if final_decision == "APPROVE":
        acc.balance -= amount
        mut.mark_account(account_id)
        if receiver_id is not None:
            session.accounts[receiver_id].balance += amount
            mut.mark_account(receiver_id)
    elif final_decision == "HOLD":
        acc.balance -= amount
        mut.mark_account(account_id)
        hold = HoldRecord(
            event_seq=seq,
            account_id=account_id,
            receiver_account_id=receiver_id,
            amount=amount,
            dhaka_hour_bucket=dhaka_hour_bucket(event["ts"]),
            status="OPEN",
        )
        session.holds[seq] = hold
        mut.upsert_hold = hold

    return acc.balance, actions


def apply_analyst_verdict(
    session: SessionState,
    ref_seq: int,
    verdict: str,
) -> LedgerMutation:
    """
    Apply ANALYST_VERDICT per Problem Statement §10.4:
    - Open HOLD + FRAUD -> release funds back to sender
    - Open HOLD + LEGIT -> capture funds; credit INTERNAL transfer receiver
    - Any FRAUD on an earlier processed TRANSFER -> mark payee confirmed_fraud
    """
    mut = LedgerMutation()

    ref_record = session.processed_by_seq.get(ref_seq)
    if (
        verdict == "FRAUD"
        and ref_record is not None
        and ref_record.is_valid_history
        and ref_record.event_type == "TRANSFER"
    ):
        payee_acc = ref_record.payload["counterparty"]["account_id"]
        if payee_acc not in session.confirmed_fraud_payees:
            session.confirmed_fraud_payees.add(payee_acc)
            mut.added_fraud_payee = payee_acc

    hold = session.holds.get(ref_seq)
    if hold is not None and hold.status == "OPEN":
        if verdict == "FRAUD":
            hold.status = "RELEASED_FRAUD"
            session.accounts[hold.account_id].balance += hold.amount
            mut.mark_account(hold.account_id)
            mut.upsert_hold = hold
        elif verdict == "LEGIT":
            hold.status = "CAPTURED_LEGIT"
            if hold.receiver_account_id is not None:
                session.accounts[hold.receiver_account_id].balance += hold.amount
                mut.mark_account(hold.receiver_account_id)
            mut.upsert_hold = hold

    return mut
