"""xorloom-10 主链路验收：黑匣版本未登记禁升册（甲路径，只走这一条）。

覆盖任务要求的三个假绿面且强制同源一致：
* 版本登记面  GET /api/versions + version_gate（唯一事实源 blackbox_versions）；
* 升册动作面 POST /api/spindle/formal/propose（事务内版本门 + 拦截入废块匣 + 拒写灯）；
* 册内版本面 GET  /api/spindle/formal（每行实时加盖登记状态，未登记不得绿）；
另覆盖温升内存板不得把未登记版本判成齐套绿（现象乙）。

复现条件与任务书一致：班次 LOOM-VER-3、版本戳未登记（V=10）、升册前正式行数已知。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from xorloom.app import create_app
from xorloom import db
from xorloom.comb.parser import build_header_bytes, build_tooth_record
from xorloom.spindle import version_gate

SHIFT = "LOOM-VER-3"
UNREG_VERSION = 10  # 与编号 xorloom-10 / 第 10 刀呼应；种子只登记 1/2/3


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app())


def _token(client: TestClient) -> str:
    r = client.post("/api/auth/login", json={"username": "loom01", "password": "loom01"})
    assert r.status_code == 200
    return r.json()["token"]


def _auth(token: str) -> dict:
    return {"X-Xorloom-Token": token}


def _formal_count() -> int:
    conn = db.connect()
    try:
        return int(conn.execute("SELECT COUNT(*) AS c FROM formal_cuts").fetchone()["c"])
    finally:
        conn.close()


def _green_trace_v2(client: TestClient, token: str, label: str) -> int:
    """投喂一条帧内版本=2（已登记）的合法 COMB 流，返回预览绿迹 id。"""
    bw = 48
    stream = build_header_bytes(2, bw, 9011) + build_tooth_record(bw, 1, 3, b"G01X12.5")
    r = client.post("/api/loom/feed", headers=_auth(token),
                    json={"label": label, "raw_hex": stream.hex()})
    assert r.status_code == 200, r.text
    assert r.json()["parse_ok"] is True
    traces = client.get("/api/spindle/traces", headers=_auth(token)).json()
    return int(traces[0]["id"])


def test_registry_source_is_db_and_unknown_means_unregistered():
    # 旧实现的漏洞：常量集合有、表里无行时 is_version_allowed 竟返回 True。
    assert version_gate.is_version_registered(UNREG_VERSION) is False
    assert version_gate.is_version_registered(999_999) is False
    assert version_gate.is_version_registered(-1) is False
    assert version_gate.is_version_registered(None) is False
    assert version_gate.is_version_registered(2) is True
    ok, reason = version_gate.evaluate_version(UNREG_VERSION)
    assert (ok, reason) == (False, "version_unregistered")


def test_canonical_loom_ver3_unregistered_promotion_is_rejected(client: TestClient):
    token = _token(client)
    trace_id = _green_trace_v2(client, token, "X10  canonical LOOM-VER-3 green trace")
    before = _formal_count()

    # 复现：班次 LOOM-VER-3 + 未登记版本戳 10；升册前正式行数已知。
    r = client.post(
        "/api/spindle/formal/propose",
        headers=_auth(token),
        json={
            "trace_id": trace_id,
            "book_no": "FC-LOOM-VER-3-XORLOOM10-CANON",
            "version": UNREG_VERSION,
            "shift_code": SHIFT,
            "loom_id": 3,
        },
    )
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["ok"] is False
    assert body["decision"] == "rejected"
    assert body["reason"] == "version_unregistered"
    assert body["scrap_id"] is not None

    # 甲路径硬指标：正式行零增。
    after = _formal_count()
    assert after == before, f"未登记升册导致正式行增加 {after - before}"

    # 册内版本面：正式册里根本没有 v10 行。
    formals = client.get("/api/spindle/formal", headers=_auth(token)).json()
    assert all(row["version"] != UNREG_VERSION for row in formals)

    # 废块匣：必须有版本门的拦截记录（旧缺陷是零记录），且明细同源可追溯。
    scrap = client.get("/api/scrap/box", headers=_auth(token)).json()
    gate_records = [
        s for s in scrap
        if s["reason_code"] == "version_unregistered"
        and json.loads(s["detail"] or "{}").get("stage") == "promotion_version_gate"
        and json.loads(s["detail"] or "{}").get("shift_code") == SHIFT
        and json.loads(s["detail"] or "{}").get("version") == UNREG_VERSION
    ]
    assert len(gate_records) >= 1, "废块匣缺少 LOOM-VER-3/v10 的门闸拦截记录"

    # 版本门把拒写灯：锁存点亮，最近一次拒绝就是本次。
    gate = client.get("/api/spindle/version-gate", headers=_auth(token)).json()
    assert gate["reject_lit"] is True
    assert gate["lamp"] == "reject"
    assert gate["last_rejection"]["reason_code"] == "version_unregistered"
    assert gate["last_rejection"]["shift_code"] == SHIFT
    assert gate["last_rejection"]["version"] == UNREG_VERSION

    # 版本登记面：登记簿中 v10 不是有效登记。
    versions = client.get("/api/versions", headers=_auth(token)).json()
    v10 = [v for v in versions if v["version"] == UNREG_VERSION]
    assert not v10 or v10[0]["registered"] == 0


def test_three_surfaces_share_one_registry_source(client: TestClient):
    """登记面登记 -> 解析面/升册面/册内面同时转真；注销后册内面立即标未登记。"""
    token = _token(client)
    v = 7101

    # 登记面写入登记簿。
    r = client.post("/api/versions", headers=_auth(token),
                     json={"version": v, "label": "同源测试v7101", "registered": True})
    assert r.status_code == 200, r.text
    assert r.json()["version"]["registered"] == 1
    assert version_gate.is_version_registered(v) is True

    # 解析面同源：同版本戳的黑匣流现在预览通过（不再误判 version_unregistered）。
    bw = 48
    stream = build_header_bytes(v, bw, 9011) + build_tooth_record(bw, 1, 9, b"SYNC")
    fr = client.post("/api/loom/feed", headers=_auth(token),
                     json={"label": "X10 同源 v7101 流", "raw_hex": stream.hex()}).json()
    assert fr["parse_ok"] is True, fr["scrap_reasons"]
    trace_id = int(client.get("/api/spindle/traces", headers=_auth(token)).json()[0]["id"])

    # 升册动作面：登记后一次晋升成功，正式行落账。
    before = _formal_count()
    pr = client.post(
        "/api/spindle/formal/propose", headers=_auth(token),
        json={"trace_id": trace_id, "book_no": "FC-SYNC-7101", "version": v,
              "shift_code": SHIFT, "claim_key": "x10-sync-7101--once"},
    )
    assert pr.status_code == 200, pr.text
    assert pr.json()["ok"] is True
    formal_id = pr.json()["formal_id"]
    assert _formal_count() == before + 1

    # 册内版本面：该行加盖同源「已登记」。
    rows = client.get("/api/spindle/formal", headers=_auth(token)).json()
    row = next(r for r in rows if r["id"] == formal_id)
    assert row["version_registered"] is True
    assert row["registration_status"] == "registered"
    assert row["book_valid"] is True

    # 登记面注销该版本 -> 升册面立即硬拒；册内面旧行也实时翻成未登记（不做假绿）。
    client.post("/api/versions", headers=_auth(token),
                json={"version": v, "label": "同源测试v7101", "registered": False})
    denied = client.post(
        "/api/spindle/formal/propose", headers=_auth(token),
        json={"trace_id": trace_id, "book_no": "FC-SYNC-7101-REVOKED", "version": v,
              "shift_code": SHIFT, "claim_key": "x10-sync-7101-revoked"},
    )
    assert denied.status_code == 409
    assert denied.json()["reason"] == "version_unregistered"
    assert _formal_count() == before + 1  # 注销后的尝试零增

    rows = client.get("/api/spindle/formal", headers=_auth(token)).json()
    row = next(r for r in rows if r["id"] == formal_id)
    assert row["version_registered"] is False
    assert row["registration_status"] == "unregistered"
    assert row["book_valid"] is False


def test_heat_board_does_not_fake_kit_green_for_unregistered(client: TestClient):
    """现象乙：温升在阈但版本未登记 -> 齐套红；登记且低温 -> 齐套绿。"""
    token = _token(client)
    client.post("/api/versions", headers=_auth(token),
                 json={"version": 7102, "label": "温升同源v7102", "registered": True})

    # 未登记 v10 + 内存远低于阈：温升面绿，但齐套判定必须红。
    r1 = client.post("/api/heat/sample", headers=_auth(token), json={
        "loom_id": 3, "mem_kb": 64, "threshold_kb": 1024, "version": UNREG_VERSION,
        "chunk_hex": ["00" * 16],
    })
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["thermal_ok"] is True
    assert b1["version_registered"] is False
    assert b1["kit_ready"] is False
    assert b1["kit_green"] is False
    assert b1["blocked_reason"] == "version_unregistered"

    board = client.get("/api/heat/board", headers=_auth(token)).json()
    row1 = next(h for h in board if h["id"] == b1["id"])
    assert row1["kit_ready"] is False
    assert row1["kit_green"] == 0
    assert row1["version_registered"] is False

    # 已登记 v7102 + 低温 -> 齐套绿。
    r2 = client.post("/api/heat/sample", headers=_auth(token), json={
        "loom_id": 3, "mem_kb": 128, "threshold_kb": 1024, "version": 7102,
        "chunk_hex": ["a5" * 16],
    })
    b2 = r2.json()
    assert b2["thermal_ok"] is True and b2["kit_ready"] is True and b2["kit_green"] is True

    # 已登记但温升越阈 -> 齐套仍红（第 15 刀语义不被版本闸掩盖）。
    r3 = client.post("/api/heat/sample", headers=_auth(token), json={
        "loom_id": 3, "mem_kb": 2048, "threshold_kb": 1024, "version": 7102,
    })
    assert r3.json()["kit_ready"] is False
    assert r3.json()["blocked_reason"] == "thermal_over"


def test_gate_lamp_ack_clears(client: TestClient):
    token = _token(client)
    status = client.get("/api/spindle/version-gate", headers=_auth(token)).json()
    assert status["reject_lit"] is True  # 前面的 canonical 拒绝已点亮
    ack = client.post("/api/spindle/version-gate/ack", headers=_auth(token))
    assert ack.status_code == 200
    assert ack.json()["reject_lit"] is False
    # 消灯不抹流水：最近拒绝记录仍在。
    status2 = client.get("/api/spindle/version-gate", headers=_auth(token)).json()
    assert status2["reject_lit"] is False
    assert status2["last_rejection"] is not None
