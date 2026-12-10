"""正式切削册 — xorloom-10 主链路：黑匣版本未登记禁升册（甲路径，硬拒）。

升册唯一入口 :func:`propose_book` 的不变量：

1. 版本是否登记只认 ``blackbox_versions`` 登记簿（``version_gate`` 同源判定）；
2. 未登记 / 非法版本：**不写 formal_cuts 一行**，改为写废块匣拦截记录、
   门闸决策流水并点亮拒写灯，返回 409；
3. 判定与落账在同一个 ``BEGIN IMMEDIATE`` 写事务内完成，配合 busy_timeout，
   两台织机并发同一未登记版本时不会出现「两行都成」；
4. 调用方给出 ``claim_key`` 时，升册主张靠主键 + 正式册部分唯一索引幂等，
   同一主张并发只有一条正式行。

读侧 :func:`list_formal_books` 对每行用同一张登记簿实时标注登记状态，
册内版本面不可能把未登记版本渲染成已登记绿。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from xorloom import db
from xorloom.spindle import version_gate

FORMAL_STATUS_PROMOTED = "promoted"


def list_formal_books(limit: int = 40) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, trace_id, book_no, version, status, promoted_at, "
            "shift_code, loom_id, actor, claim_key "
            "FROM formal_cuts ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        reg_map = version_gate.registered_map(conn)
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            registered = bool(reg_map.get(int(item["version"]), False))
            item["version_registered"] = registered
            item["registration_status"] = "registered" if registered else "unregistered"
            item["book_valid"] = registered and item["status"] == FORMAL_STATUS_PROMOTED
            out.append(item)
        return out
    finally:
        conn.close()


def count_formal_rows(conn: sqlite3.Connection | None = None) -> int:
    own = conn is None
    c = conn or db.connect()
    try:
        return int(c.execute("SELECT COUNT(*) AS c FROM formal_cuts").fetchone()["c"])
    finally:
        if own:
            c.close()


def _deny(
    conn: sqlite3.Connection,
    *,
    version: int,
    reason: str,
    trace: sqlite3.Row | None,
    trace_id: int,
    book_no: str,
    shift_code: str | None,
    loom_id: int | None,
    actor: str | None,
    light_lamp: bool = True,
    scrap_reason: str | None = None,
) -> dict[str, Any]:
    """在已开启的写事务内落「决策流水 + 废块匣拦截 + 拒写灯」，返回拒绝结果。"""
    detail = {
        "stage": "promotion_version_gate",
        "shift_code": shift_code,
        "actor": actor,
        "loom_id": loom_id,
        "trace_id": trace_id,
        "book_no": book_no,
        "version": version,
        "gate_reason": reason,
        "preview_ok": bool(trace["preview_ok"]) if trace is not None else None,
    }
    decision_id = version_gate.record_decision(
        conn,
        version=version if isinstance(version, int) else -1,
        decision=version_gate.DECISION_REJECT,
        reason_code=reason,
        shift_code=shift_code,
        actor=actor,
        loom_id=loom_id,
        trace_id=trace_id,
        book_no=book_no,
        detail=detail,
        light_reject_lamp=light_lamp,
    )
    scrap_id: int | None = None
    if reason in (version_gate.REASON_UNREGISTERED, version_gate.REASON_NEGATIVE):
        reason_code = scrap_reason or version_gate.REASON_UNREGISTERED
        cur = conn.execute(
            "INSERT INTO scrap_blocks(feed_id, reason_code, detail) VALUES (?,?,?)",
            (trace["feed_id"] if trace is not None else None, reason_code,
             json.dumps(detail, ensure_ascii=False)),
        )
        scrap_id = int(cur.lastrowid)
    return {
        "ok": False,
        "decision": "rejected",
        "error": reason,
        "reason": reason,
        "http_status": 409,
        "version": version,
        "shift_code": shift_code,
        "trace_id": trace_id,
        "book_no": book_no,
        "scrap_id": scrap_id,
        "gate_decision_id": decision_id,
        "reject_lit": True,
        "message": "黑匣版本未登记，版本门拒写：正式切削册零增，拦截已入废块匣",
    }


def propose_book(
    trace_id: int,
    book_no: str,
    version: int,
    *,
    shift_code: str | None = None,
    loom_id: int | None = None,
    actor: str | None = None,
    claim_key: str | None = None,
) -> dict[str, Any]:
    """晋升正式册入口（甲路径）：过版本门才落正式行，未登记一律硬拒。"""
    conn = db.connect()
    try:
        # 立即取写锁：把「门闸判定 + 正式行写入」串行化，根治并发双成。
        conn.execute("BEGIN IMMEDIATE")

        trace = conn.execute(
            "SELECT id, feed_id, preview_ok FROM cut_traces WHERE id=?", (trace_id,)
        ).fetchone()
        if trace is None:
            conn.rollback()
            return {
                "ok": False,
                "decision": "rejected",
                "error": version_gate.REASON_TRACE_MISSING,
                "reason": version_gate.REASON_TRACE_MISSING,
                "http_status": 404,
                "trace_id": trace_id,
                "message": "切削迹不存在，无法升册",
            }

        # 主链第一闸：黑匣版本戳必须在登记簿中有效登记（同源表）。
        allowed, gate_reason = version_gate.evaluate_version(version, conn=conn)
        if not allowed:
            result = _deny(
                conn,
                version=version,
                reason=gate_reason,
                trace=trace,
                trace_id=trace_id,
                book_no=book_no,
                shift_code=shift_code,
                loom_id=loom_id,
                actor=actor,
            )
            conn.commit()
            return result

        # 版本已登记后，再要求切削迹预览为绿。
        if not trace["preview_ok"]:
            result = _deny(
                conn,
                version=version,
                reason=version_gate.REASON_PREVIEW_NOT_GREEN,
                trace=trace,
                trace_id=trace_id,
                book_no=book_no,
                shift_code=shift_code,
                loom_id=loom_id,
                actor=actor,
                scrap_reason=None,
            )
            conn.commit()
            return result

        # 幂等主张：同一 claim_key 的并发/重复升册只允许一条正式行。
        if claim_key:
            existing_claim = conn.execute(
                "SELECT claim_key, formal_id FROM promotion_claims WHERE claim_key=?",
                (claim_key,),
            ).fetchone()
            if existing_claim is not None:
                decision_id = version_gate.record_decision(
                    conn,
                    version=version,
                    decision=version_gate.DECISION_REJECT,
                    reason_code=version_gate.REASON_CLAIM_DUPLICATE,
                    shift_code=shift_code,
                    actor=actor,
                    loom_id=loom_id,
                    trace_id=trace_id,
                    book_no=book_no,
                    detail={"stage": "promotion_claim", "claim_key": claim_key,
                            "existing_formal_id": existing_claim["formal_id"]},
                    light_reject_lamp=True,
                )
                conn.commit()
                return {
                    "ok": False,
                    "decision": "duplicate",
                    "error": version_gate.REASON_CLAIM_DUPLICATE,
                    "reason": version_gate.REASON_CLAIM_DUPLICATE,
                    "http_status": 409,
                    "claim_key": claim_key,
                    "existing_formal_id": existing_claim["formal_id"],
                    "gate_decision_id": decision_id,
                    "message": "同一升册主张已晋升，禁止重复入账",
                }
            conn.execute(
                "INSERT INTO promotion_claims(claim_key, version, trace_id, book_no) "
                "VALUES (?,?,?,?)",
                (claim_key, version, trace_id, book_no),
            )

        cur = conn.execute(
            "INSERT INTO formal_cuts"
            "(trace_id, book_no, version, status, promoted_at, shift_code, loom_id, actor, claim_key) "
            "VALUES (?,?,?, ?, datetime('now'), ?,?,?,?)",
            (
                trace_id,
                book_no,
                version,
                FORMAL_STATUS_PROMOTED,
                shift_code,
                loom_id,
                actor,
                claim_key,
            ),
        )
        formal_id = int(cur.lastrowid)
        if claim_key:
            conn.execute(
                "UPDATE promotion_claims SET formal_id=? WHERE claim_key=?",
                (formal_id, claim_key),
            )
        decision_id = version_gate.record_decision(
            conn,
            version=version,
            decision=version_gate.DECISION_ALLOW,
            reason_code=version_gate.REASON_OK,
            shift_code=shift_code,
            actor=actor,
            loom_id=loom_id,
            trace_id=trace_id,
            book_no=book_no,
            detail={"stage": "promotion", "formal_id": formal_id, "claim_key": claim_key},
        )
        conn.commit()
        return {
            "ok": True,
            "decision": "allowed",
            "formal_id": formal_id,
            "status": FORMAL_STATUS_PROMOTED,
            "version": version,
            "version_registered": True,
            "claim_key": claim_key,
            "gate_decision_id": decision_id,
            "message": "版本已登记且预览通过，正式切削册已增一行",
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def book_with_trace(formal_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT f.id, f.trace_id, f.book_no, f.version, f.status, f.promoted_at, "
            "f.shift_code, f.loom_id, f.actor, f.claim_key, t.summary_json "
            "FROM formal_cuts f LEFT JOIN cut_traces t ON t.id=f.trace_id WHERE f.id=?",
            (formal_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        if row["summary_json"]:
            data["trace_summary"] = json.loads(row["summary_json"])
        data.pop("summary_json", None)
        data["version_registered"] = version_gate.is_version_registered(data["version"])
        return data
    finally:
        conn.close()
