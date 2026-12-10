"""黑匣版本登记簿 + 版本门闸 — xorloom-10 唯一登记事实源。

三条面（版本登记面 / 升册动作面 / 册内版本面）以及温升内存板的齐套判定，
都必须经由本模块读取 ``blackbox_versions`` 表，禁止再各自维护一份登记结论：

* 登记面：``registered_versions`` / ``upsert_version`` 读写登记簿；
* 升册面：``evaluate_version`` 在升册事务内做权威判定并写决策流水；
* 册内面：``registered_map`` 给正式册每行加盖同源登记状态；
* 温升板：``is_version_registered`` 决定齐套绿是否成立。

历史上 ``is_version_allowed`` 在「常量集合有、表里无行」时返回 True，
是典型的两处事实源分叉假绿；此处一律以登记簿表为准，查无此版即未登记。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from xorloom import db
from xorloom.comb.constants import REGISTERED_BLACKBOX_VERSIONS

# 仅用于首启播种的默认登记白名单；运行期判定不再直接读它。
SEED_REGISTERED_VERSIONS = tuple(sorted(REGISTERED_BLACKBOX_VERSIONS))

DECISION_ALLOW = "allow"
DECISION_REJECT = "reject"

REASON_OK = "ok"
REASON_NEGATIVE = "negative_version"
REASON_UNREGISTERED = "version_unregistered"
REASON_PREVIEW_NOT_GREEN = "preview_not_green"
REASON_TRACE_MISSING = "trace_missing"
REASON_CLAIM_DUPLICATE = "promotion_claim_duplicate"

LAMP_KEY = "version_reject_lit"


# ---------------------------------------------------------------------------
# 登记簿（版本登记面）
# ---------------------------------------------------------------------------

def registered_versions() -> list[dict[str, Any]]:
    """登记簿全量行（含 registered=0 的注销留痕行）。"""
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT version, label, registered FROM blackbox_versions ORDER BY version"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def registered_version_set(conn: sqlite3.Connection | None = None) -> set[int]:  # noqa: F821
    """当前有效登记版本戳集合（registered=1）。"""
    own = conn is None
    c = conn or db.connect()
    try:
        rows = c.execute(
            "SELECT version FROM blackbox_versions WHERE registered = 1"
        ).fetchall()
        return {int(r["version"]) for r in rows}
    finally:
        if own:
            c.close()


def registered_map(conn: sqlite3.Connection | None = None) -> dict[int, bool]:  # noqa: F821
    """version -> 是否已登记，供册内面/温升面逐行同源标注。"""
    own = conn is None
    c = conn or db.connect()
    try:
        rows = c.execute("SELECT version, registered FROM blackbox_versions").fetchall()
        return {int(r["version"]): bool(r["registered"]) for r in rows}
    finally:
        if own:
            c.close()


def is_version_registered(version: int | None, conn: sqlite3.Connection | None = None) -> bool:  # noqa: F821
    """权威判定：登记簿中存在且 registered=1 才算已登记；查无此版即未登记。"""
    if version is None or not isinstance(version, int) or isinstance(version, bool) or version < 0:
        return False
    own = conn is None
    c = conn or db.connect()
    try:
        row = c.execute(
            "SELECT registered FROM blackbox_versions WHERE version = ?", (int(version),)
        ).fetchone()
        return row is not None and bool(row["registered"])
    finally:
        if own:
            c.close()


# 向后兼容旧调用名：语义已收紧为「以登记簿表为唯一源」。
def is_version_allowed(version: int) -> bool:
    return is_version_registered(version)


def upsert_version(
    version: int,
    label: str | None = None,
    registered: bool = True,
    conn: sqlite3.Connection | None = None,  # noqa: F821
) -> dict[str, Any]:
    """登记簿写入（登记 / 改标签 / 注销）。"""
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise ValueError("version 必须是非负整数")
    own = conn is None
    c = conn or db.connect()
    try:
        existing = c.execute(
            "SELECT label FROM blackbox_versions WHERE version=?", (version,)
        ).fetchone()
        if existing is None:
            c.execute(
                "INSERT INTO blackbox_versions(version, label, registered) VALUES (?,?,?)",
                (version, label or f"黑匣v{version}", 1 if registered else 0),
            )
        else:
            c.execute(
                "UPDATE blackbox_versions SET label=COALESCE(?, label), registered=? WHERE version=?",
                (label, 1 if registered else 0, version),
            )
        if own:
            c.commit()
        row = c.execute(
            "SELECT version, label, registered FROM blackbox_versions WHERE version=?", (version,)
        ).fetchone()
        return dict(row)
    finally:
        if own:
            c.close()


# ---------------------------------------------------------------------------
# 门闸判定（升册动作面）
# ---------------------------------------------------------------------------

def evaluate_version(version: int | None, conn: sqlite3.Connection | None = None) -> tuple[bool, str]:
    """返回 (允许?, 原因码)。任何未登记/非法戳一律拒绝。"""
    if version is None or not isinstance(version, int) or isinstance(version, bool):
        return False, REASON_UNREGISTERED
    if version < 0:
        return False, REASON_NEGATIVE
    if not is_version_registered(version, conn=conn):
        return False, REASON_UNREGISTERED
    return True, REASON_OK


def gate_header_version(version: int) -> tuple[bool, str]:
    """帧头版本戳闸门（供解析面之外的旧调用方使用）。"""
    return evaluate_version(version)


def record_decision(
    conn: sqlite3.Connection,
    *,
    version: int,
    decision: str,
    reason_code: str,
    shift_code: str | None = None,
    actor: str | None = None,
    loom_id: int | None = None,
    trace_id: int | None = None,
    book_no: str | None = None,
    detail: dict[str, Any] | None = None,
    light_reject_lamp: bool = False,
) -> int:
    """在调用方事务内写一条门闸决策流水；拒写时同步点亮锁存灯。"""
    cur = conn.execute(
        "INSERT INTO version_gate_decisions"
        "(shift_code, actor, loom_id, version, trace_id, book_no, decision, reason_code, detail) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (
            shift_code,
            actor,
            loom_id,
            int(version) if isinstance(version, int) else -1,
            trace_id,
            book_no,
            decision,
            reason_code,
            json.dumps(detail or {}, ensure_ascii=False),
        ),
    )
    decision_id = int(cur.lastrowid)
    if light_reject_lamp:
        conn.execute(
            "INSERT INTO gate_state(key, value, updated_at) VALUES (?, '1', datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value='1', updated_at=datetime('now')",
            (LAMP_KEY,),
        )
        conn.execute(
            "INSERT INTO gate_state(key, value, updated_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
            ("last_reject_decision_id", str(decision_id)),
        )
    return decision_id


def ack_reject_lamp() -> dict[str, Any]:
    """织工确认拒写后消灯（流水保留）。"""
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO gate_state(key, value, updated_at) VALUES (?, '0', datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value='0', updated_at=datetime('now')",
            (LAMP_KEY,),
        )
        conn.commit()
        return gate_status(conn)
    finally:
        conn.close()


def _state_value(conn: sqlite3.Connection, key: str) -> str | None:  # noqa: F821
    row = conn.execute("SELECT value FROM gate_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def gate_status(
    conn: sqlite3.Connection | None = None,
    recent_limit: int = 12,
) -> dict[str, Any]:
    """门闸面板状态：拒写灯 + 最近判定 + 拒绝计数。"""
    own = conn is None
    c = conn or db.connect()
    try:
        lamp = _state_value(c, LAMP_KEY)
        reject_lit = lamp == "1"
        last = c.execute(
            "SELECT * FROM version_gate_decisions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        last_reject = c.execute(
            "SELECT * FROM version_gate_decisions WHERE decision='reject' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        reject_count = c.execute(
            "SELECT COUNT(*) AS c FROM version_gate_decisions WHERE decision='reject'"
        ).fetchone()["c"]
        allow_count = c.execute(
            "SELECT COUNT(*) AS c FROM version_gate_decisions WHERE decision='allow'"
        ).fetchone()["c"]
        recent_rows = c.execute(
            "SELECT * FROM version_gate_decisions ORDER BY id DESC LIMIT ?",
            (recent_limit,),
        ).fetchall()

        def _shape(r: Any) -> dict[str, Any] | None:
            if r is None:
                return None
            d = dict(r)
            if d.get("detail"):
                try:
                    d["detail_json"] = json.loads(d["detail"])
                except (ValueError, TypeError):
                    d["detail_json"] = None
            return d

        return {
            "reject_lit": reject_lit,
            "lamp": "reject" if reject_lit else "pass",
            "reject_count": int(reject_count),
            "allow_count": int(allow_count),
            "last_decision": _shape(last),
            "last_rejection": _shape(last_reject),
            "recent": [_shape(r) for r in recent_rows],
        }
    finally:
        if own:
            c.close()
