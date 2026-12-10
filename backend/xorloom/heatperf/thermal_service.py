"""温升内存板 — XOR 折皱摘要与「齐套」判定。

xorloom-10 现象乙修复：齐套绿不再只看内存是否越阈，还必须通过版本登记闸。
版本登记状态与正式册/门闸同源于 ``blackbox_versions`` 表，因此
「温升面把未登记版本标成已登记齐套」的假绿在数据层即不可能出现。

字段约定（API 边界）：
* ``thermal_ok`` / 库内 ``kit_green``：纯温升阈值结论（mem_kb <= threshold_kb）；
* ``version_registered``：登记簿同源结论（未带版本戳时为 None）；
* ``kit_ready`` / 输出 ``kit_green``：最终齐套结论 = 温升通过 且 版本已登记。
"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.xor_lane import xor_lane_over_buffer
from xorloom.spindle import version_gate


def _kit_verdict(
    thermal_ok: bool, version: int | None
) -> tuple[bool, bool | None, str | None]:
    """返回 (最终齐套, 版本登记态, 拦截原因)。"""
    if version is None:
        return False, None, "version_missing"
    registered = version_gate.is_version_registered(version)
    if not registered:
        return False, False, version_gate.REASON_UNREGISTERED
    if not thermal_ok:
        return False, True, "thermal_over"
    return True, True, None


def sample_memory(
    loom_id: int,
    mem_kb: int,
    threshold_kb: int,
    chunks: list[bytes],
    version: int | None = None,
) -> dict[str, Any]:
    digest = xor_lane_over_buffer(chunks)
    thermal_ok = 1 if mem_kb <= threshold_kb else 0
    kit_ready, version_registered, blocked_reason = _kit_verdict(bool(thermal_ok), version)
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO thermal_samples"
            "(loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green, version) "
            "VALUES (?,?,?,?,?,?)",
            (
                loom_id,
                mem_kb,
                threshold_kb,
                digest.hex(),
                # 库内 kit_green 保留温升阈值位；最终齐套由读侧/响应按同源规则计算。
                thermal_ok,
                version,
            ),
        )
        conn.commit()
        return {
            "id": cur.lastrowid,
            "loom_id": loom_id,
            "mem_kb": mem_kb,
            "threshold_kb": threshold_kb,
            "thermal_ok": bool(thermal_ok),
            "version": version,
            "version_registered": version_registered,
            "kit_green": bool(kit_ready),
            "kit_ready": bool(kit_ready),
            "blocked_reason": blocked_reason,
            "xor_digest_hex": digest.hex(),
        }
    finally:
        conn.close()


def board_rows(limit: int = 60) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green, "
            "version, sampled_at FROM thermal_samples ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        reg_map = version_gate.registered_map(conn)
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            version = item.get("version")
            thermal_ok = bool(item["kit_green"])  # 库内列为温升阈值位
            item["thermal_ok"] = thermal_ok
            if version is None:
                item["version_registered"] = None
                kit_ready = False
                blocked = "version_missing"
            else:
                registered = bool(reg_map.get(int(version), False))
                item["version_registered"] = registered
                if not registered:
                    kit_ready, blocked = False, version_gate.REASON_UNREGISTERED
                elif not thermal_ok:
                    kit_ready, blocked = False, "thermal_over"
                else:
                    kit_ready, blocked = True, None
            item["kit_ready"] = kit_ready
            # API 边界的 kit_green 即「齐套绿」最终结论，供既有前端/校验直接读取。
            item["kit_green"] = 1 if kit_ready else 0
            item["blocked_reason"] = blocked
            out.append(item)
        return out
    finally:
        conn.close()


def latest_kit_status(loom_id: int) -> dict[str, Any] | None:
    rows = board_rows(limit=60)
    for item in rows:
        if item["loom_id"] == loom_id:
            return item
    return None
