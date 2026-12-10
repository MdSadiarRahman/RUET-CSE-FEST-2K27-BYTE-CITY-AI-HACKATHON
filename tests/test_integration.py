from __future__ import annotations

import asyncio
import copy
from pathlib import Path

import httpx
import pytest

from app.main import create_app


def _session_start(sid: str, balance: int = 50000, cap: int = 2, gap_ms: int = 300, rules: list | None = None) -> dict:
    if rules is None:
        rules = [
            {
                "id": "R-BIG",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the amount is 20000 Taka or more, then hold it for the analysts "
                    "as an account takeover, and don't check any further rules."
                ),
            }
        ]
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap_ms,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules,
            },
        },
    }


def _transfer(sid: str, seq: int, amount: int, ts: str = "2026-12-10T23:00:00+06:00", acc: str = "A-1", cid: str = "C-1") -> dict:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": {
            "id": cid,
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 500,
            "last_active_days": 1,
            "avg_monthly_out": 30000,
            "home_geo": "Dhaka",
        },
        "account_id": acc,
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-1",
            "bank": "Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }


@pytest.mark.asyncio
async def test_validation_errors_do_not_consume_seq(tmp_path: Path) -> None:
    app = create_app(db_path=str(tmp_path / "val.db"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Unknown session
            r0 = await client.post("/decide", json=_transfer("S-NOPE", 2, 100))
            assert r0.status_code == 400
            assert r0.json() == {"error": "UNKNOWN_SESSION"}

            # Malformed JSON
            r_bad = await client.post("/decide", content=b"{not-json")
            assert r_bad.status_code == 400
            assert r_bad.json() == {"error": "MALFORMED_JSON"}

            # Start valid session
            assert (await client.post("/decide", json=_session_start("S-V"))).status_code == 200

            # Invalid seq=2 (unknown account) should NOT consume seq=2
            bad_acc = _transfer("S-V", 2, 100, acc="A-NOPE")
            r_ua = await client.post("/decide", json=bad_acc)
            assert r_ua.status_code == 400
            assert r_ua.json() == {"error": "UNKNOWN_ACCOUNT"}

            # Now valid seq=2 succeeds!
            r_ok = await client.post("/decide", json=_transfer("S-V", 2, 100))
            assert r_ok.status_code == 200
            assert r_ok.json()["decision"] == "APPROVE"
            assert r_ok.json()["balance_after"] == 49900


@pytest.mark.asyncio
async def test_duplicate_mismatch_dropped_and_stale_seq(tmp_path: Path) -> None:
    app = create_app(db_path=str(tmp_path / "ooo.db"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/decide", json=_session_start("S-O", gap_ms=250))).status_code == 200

            # Send seq=2
            ev2 = _transfer("S-O", 2, 25000, ts="2026-12-10T22:40:00+06:00")
            r2 = await client.post("/decide", json=ev2)
            assert r2.status_code == 200
            assert r2.json()["decision"] == "HOLD"

            # Rules update seq=3 changes rules to APPROVE all
            upd3 = {
                "session_id": "S-O",
                "seq": 3,
                "type": "RULES_UPDATE",
                "ts": "2026-12-10T22:45:00+06:00",
                "received_at": "2026-12-10T22:45:00+06:00",
                "rules": {
                    "version": "R-2",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            }
            assert (await client.post("/decide", json=upd3)).status_code == 200

            # Duplicate of seq=2 MUST still return original HOLD response even when received_at differs!
            ev2_diff_recv = copy.deepcopy(ev2)
            ev2_diff_recv["received_at"] = "2026-12-10T22:42:15+06:00"
            r2_dup = await client.post("/decide", json=ev2_diff_recv)
            assert r2_dup.status_code == 200
            assert r2_dup.json() == r2.json()

            # Different payload on seq=2 -> 409 PAYLOAD_MISMATCH
            ev2_diff = copy.deepcopy(ev2)
            ev2_diff["amount"] = 100
            r2_mis = await client.post("/decide", json=ev2_diff)
            assert r2_mis.status_code == 409
            assert r2_mis.json() == {"error": "PAYLOAD_MISMATCH"}

            # Drop seq=4; send seq=5 -> waits gap_timeout_ms (250ms), skips 4, executes 5!
            ev5 = _transfer("S-O", 5, 5000, ts="2026-12-10T22:50:00+06:00")
            r5 = await client.post("/decide", json=ev5)
            assert r5.status_code == 200
            assert r5.json()["balance_after"] == 20000  # 50000 - 25000(hold) - 5000

            # Late copy of dropped seq=4 -> 409 STALE_SEQ
            ev4_late = _transfer("S-O", 4, 1000, ts="2026-12-10T22:48:00+06:00")
            r4_late = await client.post("/decide", json=ev4_late)
            assert r4_late.status_code == 409
            assert r4_late.json() == {"error": "STALE_SEQ"}


@pytest.mark.asyncio
async def test_422_compilation_failed_behavior(tmp_path: Path) -> None:
    app = create_app(db_path=str(tmp_path / "comp.db"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad_start = _session_start(
                "S-422",
                rules=[{"id": "BAD", "priority": 1, "enabled": True, "text": "Unparseable nonsense"}],
            )
            r1 = await client.post("/decide", json=bad_start)
            assert r1.status_code == 422
            assert r1.json() == {"error": "COMPILATION_FAILED"}

            # Duplicate of failed SESSION_START returns 422
            r1_dup = await client.post("/decide", json=bad_start)
            assert r1_dup.status_code == 422
            assert r1_dup.json() == {"error": "COMPILATION_FAILED"}

            # Night exists with default decision -> seq=2 uses default APPROVE
            r2 = await client.post("/decide", json=_transfer("S-422", 2, 1000))
            assert r2.status_code == 200
            assert r2.json()["decision"] == "APPROVE"


@pytest.mark.asyncio
async def test_30_concurrent_requests_and_session_isolation(tmp_path: Path) -> None:
    app = create_app(db_path=str(tmp_path / "conc.db"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Start 2 isolated sessions each with 10000 balance
            assert (await client.post("/decide", json=_session_start("S-A", balance=10000, rules=[]))).status_code == 200
            assert (await client.post("/decide", json=_session_start("S-B", balance=10000, rules=[]))).status_code == 200

            # Burst 30 concurrent 1000-Taka transfers (15 per session, out of seq order!)
            reqs = []
            for seq in range(2, 17):
                ts = f"2026-12-10T23:{seq:02d}:00+06:00"
                reqs.append(client.post("/decide", json=_transfer("S-A", seq, 1000, ts=ts)))
                reqs.append(client.post("/decide", json=_transfer("S-B", seq, 1000, ts=ts)))

            responses = await asyncio.gather(*reqs)
            assert all(r.status_code == 200 for r in responses)

            # In each session: first 10 (10000 balance) approve, remaining 5 decline INSUFFICIENT_FUNDS
            for sid in ("S-A", "S-B"):
                r_final = await client.post("/decide", json=_transfer(sid, 17, 1, ts="2026-12-10T23:50:00+06:00"))
                assert r_final.status_code == 200
                assert r_final.json()["decision"] == "DECLINE"
                assert r_final.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                assert r_final.json()["balance_after"] == 0


@pytest.mark.asyncio
async def test_restart_recovery_preserves_state_and_idempotency(tmp_path: Path) -> None:
    db_file = str(tmp_path / "restart.db")
    app1 = create_app(db_path=db_file)
    ev2 = _transfer("S-R", 2, 10000)

    async with app1.router.lifespan_context(app1):
        transport1 = httpx.ASGITransport(app=app1)
        async with httpx.AsyncClient(transport=transport1, base_url="http://test") as client1:
            assert (await client1.post("/decide", json=_session_start("S-R", balance=30000, rules=[]))).status_code == 200
            r2 = await client1.post("/decide", json=ev2)
            assert r2.status_code == 200
            assert r2.json()["balance_after"] == 20000

    # Simulate fresh process start against same SQLite DB
    app2 = create_app(db_path=db_file)
    async with app2.router.lifespan_context(app2):
        transport2 = httpx.ASGITransport(app=app2)
        async with httpx.AsyncClient(transport=transport2, base_url="http://test") as client2:
            r2_replay = await client2.post("/decide", json=ev2)
            assert r2_replay.status_code == 200
            assert r2_replay.json()["balance_after"] == 20000

            r3 = await client2.post("/decide", json=_transfer("S-R", 3, 5000, ts="2026-12-10T23:10:00+06:00"))
            assert r3.status_code == 200
            assert r3.json()["balance_after"] == 15000
