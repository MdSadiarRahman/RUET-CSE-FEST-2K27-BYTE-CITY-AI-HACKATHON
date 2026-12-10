from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.main import create_app


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def _assert_matches_expected(actual_status: int, actual_body: dict, expected_status: int, expected_body: dict) -> None:
    assert actual_status == expected_status
    for key in ("decision", "reason_codes", "matched_rules", "actions"):
        assert actual_body[key] == expected_body[key]

    if "balance_after" in expected_body:
        assert actual_body["balance_after"] == expected_body["balance_after"]
    else:
        assert actual_body.get("balance_after") is None

    if "facts" in expected_body:
        assert actual_body["facts"] == expected_body["facts"]

    if "explanation" in expected_body:
        assert isinstance(actual_body.get("explanation"), str)
        assert len(actual_body["explanation"]) > 0


@pytest.mark.asyncio
async def test_night_0_full_replay_with_ooo_wave(tmp_path: Path) -> None:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    app = create_app(db_path=str(tmp_path / "night0.db"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            i = 0
            while i < len(deliveries):
                d = deliveries[i]
                if d["wave"] == "seq":
                    resp = await client.post("/decide", json=d["event"])
                    _assert_matches_expected(resp.status_code, resp.json(), d["status"], d["body"])
                    i += 1
                else:
                    # Collect contiguous out-of-order block and send concurrently with 30ms stagger
                    block_id = d.get("block")
                    ooo_group = []
                    while i < len(deliveries) and deliveries[i]["wave"] == "ooo" and deliveries[i].get("block") == block_id:
                        ooo_group.append(deliveries[i])
                        i += 1

                    async def _send_staggered(idx: int, item: dict):
                        if idx > 0:
                            await asyncio.sleep(0.03 * idx)
                        r = await client.post("/decide", json=item["event"])
                        return item, r

                    results = await asyncio.gather(
                        *[_send_staggered(idx, item) for idx, item in enumerate(ooo_group)]
                    )
                    for item, r in results:
                        _assert_matches_expected(r.status_code, r.json(), item["status"], item["body"])
