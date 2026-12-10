#!/usr/bin/env python3
"""xorloom-10 端到端验收 + 升册压测（真实 HTTP，禁止只靠静态阅读）。

用法：
    python scripts/verify_xorloom10.py                 # 验收 http://127.0.0.1:14920 主展示服
    python scripts/verify_xorloom10.py --demo-url URL --demo-db PATH

脚本分两阶段：
  A. 对「收工展示服务器」(默认 14920, /workspace/data/xorloom.sqlite) 执行任务书复现：
     班次 LOOM-VER-3 + 未登记版本戳 v10，升册前正式行数已知；验证甲路径硬拒、
     正式行零增、废块匣拦截、拒写灯点亮、三表面 + 温升板同源一致；
     最后一个门闸动作定格为 canonical 拒写，保证收工页面所见即结论。
  B. 自起一台独立压测 uvicorn（14921 + 临时库），跑：
     - 200 并发未登记拒写风暴（零失败、零正式行、每条拦截入匣）；
     - 128 并发已登记升册风暴（全部成功、正式行恰好 +128）；
     - 32 织机同一 claim_key 争用（恰好 1 行，其余幂等拒绝）。
     测量 p50/p95/p99/max 并对照预算，任一不过则进程退出码非 0。

产物：verify-output/xorloom10_report.json / xorloom10_report.md / demo_snapshot.json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
OUT_DIR = ROOT / "verify-output"

SHIFT = "LOOM-VER-3"
UNREG_V = 10
STRESS_PORT = 14921

# ---- 耗时预算（localhost 真实 HTTP；违反即验收失败）----
# 64 并发是预算化 SLA 档（与 pytest 压测同量级）；200 并发为突发零失败/墙钟档。
BUDGET = {
    "reject_sla_n": 64,
    "reject_p95_ms": 800.0,
    "reject_p99_ms": 1500.0,
    "reject_wall_s": 10.0,
    "reject_burst_n": 200,
    "reject_burst_wall_s": 15.0,
    "reject_burst_p95_ms": 3000.0,
    "promote_storm_n": 128,
    "promote_p95_ms": 1000.0,
    "promote_wall_s": 20.0,
    "claim_contend_n": 32,
}

# 压测客户端放大连接池，避免客户端池排队混入服务端耗时。
STRESS_LIMITS = httpx.Limits(max_connections=512, max_keepalive_connections=256)

CHECKS: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: Any = "") -> bool:
    CHECKS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(ok)


def sql_count(db_path: str, sql: str, args: tuple = ()) -> int:
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        conn.execute("PRAGMA busy_timeout=8000")
        return int(conn.execute(sql, args).fetchone()[0])
    finally:
        conn.close()


def sql_rows(db_path: str, sql: str, args: tuple = ()) -> list[dict]:
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def detail_json(raw: Any) -> dict:
    """废块 detail 可能是门闸 JSON，也可能是投喂期的纯文本说明。"""
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(round(q * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def run_concurrent(n: int, fn) -> tuple[list[Any], list[float], float]:
    """n 个真实线程 + Barrier(n) 同时放行（不可用有界池+等 n 屏障，会自死锁）。"""
    results: list[Any] = [None] * n
    lats: list[float] = [0.0] * n
    barrier = threading.Barrier(n)

    def worker(i: int) -> None:
        barrier.wait()
        t0 = time.perf_counter()
        try:
            results[i] = fn(i)
        except Exception as exc:  # noqa: BLE001
            results[i] = {"_exc": f"{type(exc).__name__}: {exc}"}
        lats[i] = (time.perf_counter() - t0) * 1000.0

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(n)]
    wall0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=90)
    return results, lats, time.perf_counter() - wall0


def login(http: httpx.Client, username: str = "loom01", password: str = "loom01") -> str:
    r = http.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


# ---------------------------------------------------------------------------
# Phase A — 收工展示服务器的任务书复现 + 同源一致性
# ---------------------------------------------------------------------------

def phase_demo(base_url: str, demo_db: str | None) -> dict[str, Any]:
    print(f"\n================ Phase A 展示服复现 {base_url} ================")
    snap: dict[str, Any] = {"base_url": base_url}
    with httpx.Client(base_url=base_url, timeout=20.0) as http:
        health = http.get("/health")
        check("健康检查 /health", health.status_code == 200 and health.json()["status"] == "ok",
              health.text[:120])

        bad = http.post("/api/auth/login", json={"username": "loom01", "password": "wrong"})
        check("登录面：错误口令被拒(403)", bad.status_code == 403, f"status={bad.status_code}")

        token = login(http)
        H = {"X-Xorloom-Token": token}
        me = http.get("/api/auth/me", headers=H).json()
        check("登录面：loom01 登录并取回身份", me["username"] == "loom01", str(me))

        unauth = http.get("/api/spindle/formal")
        check("未带令牌访问正式册被拒(401)", unauth.status_code == 401, f"status={unauth.status_code}")

        # 页面资源：五个收工页面的骨架 + 本地化 Vue（不依赖外网 CDN）。
        index_html = http.get("/").text
        for label in ["正式切削册", "废块匣", "温升内存板", "切削迹预览", "登录"]:
            check(f"首页包含可见页面文案：{label}", label in index_html)
        vue = http.get("/assets/vendor/vue.global.prod.js")
        check("本地化 Vue 资源可访问", vue.status_code == 200 and b"createApp" in vue.content[:200000],
              f"{vue.status_code} {len(vue.content)}B")

        # 升册前正式行数（任务书要求已知）。
        if demo_db and Path(demo_db).exists():
            f_before = sql_count(demo_db, "SELECT COUNT(*) c FROM formal_cuts")
            snap["formal_count_before"] = f_before
        else:
            f_before = len(http.get("/api/spindle/formal", headers=H).json())
            snap["formal_count_before_api"] = f_before
        print(f"[复现条件] 班次={SHIFT} 版本戳={UNREG_V} 未登记；升册前正式行数={f_before}")

        versions = http.get("/api/versions", headers=H).json()
        snap["versions_before"] = versions
        reg_v = {v["version"]: bool(v["registered"]) for v in versions}
        check("版本登记面：v10 当前不是有效登记", reg_v.get(UNREG_V) is not True,
              f"registry={reg_v}")
        check("版本登记面：种子 v1/v2/v3 已登记", all(reg_v.get(v) is True for v in (1, 2, 3)))

        # 已登记的 v2 + 种子绿迹(trace#1) 允许一次正规晋升（证明门不是一刀切）。
        ok2 = http.post("/api/spindle/formal/propose", headers=H, json={
            "trace_id": 1, "book_no": "FC-LOOM-VER-3-V2-在册示范", "version": 2,
            "shift_code": SHIFT, "loom_id": 1,
            "claim_key": "demo-loom-ver-3-v2-formal",
        })
        check("已登记 v2 正规升册成功(200)", ok2.status_code == 200 and ok2.json().get("ok") is True,
              f"{ok2.status_code} {ok2.text[:160]}")
        v2_formal_id = ok2.json().get("formal_id")

        # 投喂帧内版本戳=10 的黑匣流（未登记），切削迹预览面应同源判废。
        from xorloom.comb.parser import build_header_bytes, build_tooth_record  # noqa: PLC0415
        bw = 48
        stream = build_header_bytes(UNREG_V, bw, 9011) + build_tooth_record(bw, 1, 3, b"X10-BLACKBOX")
        feed = http.post("/api/loom/feed", headers=H, json={
            "label": f"{SHIFT} 黑匣版本戳v{UNREG_V} 未登记", "raw_hex": stream.hex(),
        }).json()
        check("切削迹预览面：v10 帧被同源判 version_unregistered",
              feed["parse_ok"] is False and "version_unregistered" in feed["scrap_reasons"],
              f"parse_ok={feed['parse_ok']} reasons={feed['scrap_reasons']}")
        traces = http.get("/api/spindle/traces", headers=H).json()
        t10 = traces[0]
        check("最新迹即 v10 废迹且 preview_ok=0", t10["preview_ok"] is False and t10["id"] >= 2,
              f"trace_id={t10['id']}")
        t10_id = t10["id"]

        # 争用微缩复现：两台织机同时拿同一未登记 v10 升册（无 claim_key，只靠版本门）。
        def loom_attempt(_i: int) -> dict:
            r = http.post("/api/spindle/formal/propose", headers=H, json={
                "trace_id": t10_id, "book_no": "FC-LOOM-VER-3-XORLOOM10",
                "version": UNREG_V, "shift_code": SHIFT, "loom_id": 10 + _i,
            })
            try:
                return {"status": r.status_code, "body": r.json()}
            except Exception:  # noqa: BLE001
                return {"status": r.status_code, "body": {"raw": r.text}}

        cont_results, cont_lats, cont_wall = run_concurrent(2, loom_attempt)
        check("争用：两台织机的未登记升册均被 409 硬拒",
              all(r["status"] == 409 and r["body"].get("reason") == "version_unregistered"
                  for r in cont_results),
              json.dumps(cont_results, ensure_ascii=False)[:400])

        # 任务书 canonical 复现（本阶段最后一个门闸写动作，定格收工灯态）。
        canon = http.post("/api/spindle/formal/propose", headers=H, json={
            "trace_id": t10_id, "book_no": "FC-LOOM-VER-3-XORLOOM10",
            "version": UNREG_V, "shift_code": SHIFT, "loom_id": 3,
            "claim_key": "canonical-loom-ver-3-xorloom-10",
        })
        canon_body = canon.json()
        check("甲路径 canonical：LOOM-VER-3/v10 升册返回 409", canon.status_code == 409,
              f"{canon.status_code} {canon.text[:200]}")
        check("甲路径 canonical：响应 ok=false 且 reason=version_unregistered",
              canon_body.get("ok") is False and canon_body.get("reason") == "version_unregistered",
              json.dumps(canon_body, ensure_ascii=False)[:300])
        canon_scrap_id = canon_body.get("scrap_id")
        snap["canonical"] = {"status": canon.status_code, "body": canon_body}

        # ---- 三表面 + 温升板同源一致性 ----
        if demo_db and Path(demo_db).exists():
            f_after = sql_count(demo_db, "SELECT COUNT(*) c FROM formal_cuts")
            v10_rows = sql_rows(demo_db, "SELECT id, book_no, version, status FROM formal_cuts WHERE version=?",
                                (UNREG_V,))
            reg_table = {r["version"]: bool(r["registered"])
                         for r in sql_rows(demo_db, "SELECT version, registered FROM blackbox_versions")}
            gate_last = sql_rows(demo_db,
                                 "SELECT id, shift_code, version, decision, reason_code, book_no "
                                 "FROM version_gate_decisions ORDER BY id DESC LIMIT 1")[0]
            scrap_canon = sql_rows(demo_db, "SELECT id, reason_code, detail FROM scrap_blocks WHERE id=?",
                                   (canon_scrap_id,))
        else:
            f_after = len(http.get("/api/spindle/formal", headers=H).json())
            v10_rows = [r for r in http.get("/api/spindle/formal", headers=H).json()
                        if r["version"] == UNREG_V]
            reg_table = reg_v
            gate_last = http.get("/api/spindle/version-gate", headers=H).json()["last_rejection"]
            scrap_canon = [s for s in http.get("/api/scrap/box", headers=H).json()
                           if s["id"] == canon_scrap_id]

        check("正式行零增（仅此前 1 条已登记 v2 示范行）", f_after == f_before + 1,
              f"before={f_before} after={f_after}")
        check("册内版本面：formal_cuts 不存在任何 v10 行", len(v10_rows) == 0, str(v10_rows))

        formals = http.get("/api/spindle/formal", headers=H).json()
        consistent = all(bool(f["version_registered"]) == reg_table.get(f["version"], False)
                         for f in formals)
        check("册内版本面与登记簿同源（每行标注 == blackbox_versions）", consistent,
              json.dumps([(f["id"], f["version"], f["version_registered"]) for f in formals],
                         ensure_ascii=False))
        v2_row = next((f for f in formals if f["id"] == v2_formal_id), None)
        check("册内版本面：v2 示范行标注已登记/可入账",
              v2_row is not None and v2_row["version_registered"] is True
              and v2_row["status"] == "promoted", str(v2_row))

        scrap = http.get("/api/scrap/box", headers=H).json()
        gate_v10 = [s for s in scrap
                    if s["reason_code"] == "version_unregistered"
                    and detail_json(s.get("detail")).get("stage") == "promotion_version_gate"]
        check("废块匣：canonical 拦截记录存在且明细含 LOOM-VER-3/v10",
              bool(scrap_canon) and detail_json(scrap_canon[0].get("detail")).get("shift_code") == SHIFT
              and detail_json(scrap_canon[0].get("detail")).get("version") == UNREG_V,
              f"scrap_id={canon_scrap_id}")
        check("废块匣：争用+canonical 共留下至少 3 条升册门拦截", len(gate_v10) >= 3,
              f"gate_v10_records={len(gate_v10)}")

        gate = http.get("/api/spindle/version-gate", headers=H).json()
        check("版本登记面→门闸：拒写灯锁存点亮", gate["reject_lit"] is True and gate["lamp"] == "reject",
              f"reject_count={gate['reject_count']}")
        last = gate["last_rejection"] or {}
        check("门闸最近一次拒写定格为 canonical LOOM-VER-3/v10",
              last.get("version") == UNREG_V and last.get("shift_code") == SHIFT
              and last.get("book_no") == "FC-LOOM-VER-3-XORLOOM10",
              json.dumps(last, ensure_ascii=False)[:300])

        # 现象乙：温升内存板不得对未登记版本给齐套绿。
        heat_bad = http.post("/api/heat/sample", headers=H, json={
            "loom_id": 3, "mem_kb": 64, "threshold_kb": 1024, "version": UNREG_V,
            "chunk_hex": ["00" * 16],
        }).json()
        check("温升板：v10 低温但齐套判定为红（阻断原因 version_unregistered）",
              heat_bad["thermal_ok"] is True and heat_bad["kit_ready"] is False
              and heat_bad["kit_green"] is False and heat_bad["blocked_reason"] == "version_unregistered",
              json.dumps(heat_bad, ensure_ascii=False))
        board = http.get("/api/heat/board", headers=H).json()
        hrow = next(h for h in board if h["id"] == heat_bad["id"])
        check("温升板读侧同源：板行 kit_green=0 且 version_registered=false",
              hrow["kit_green"] == 0 and hrow["kit_ready"] is False
              and hrow["version_registered"] is False)
        heat_ok = http.post("/api/heat/sample", headers=H, json={
            "loom_id": 1, "mem_kb": 128, "threshold_kb": 1024, "version": 2,
        }).json()
        check("温升板：已登记 v2 + 低温 => 齐套绿", heat_ok["kit_ready"] is True,
              json.dumps(heat_ok, ensure_ascii=False))

        snap.update({
            "formal_count_after": f_after,
            "formals": formals,
            "gate_status": gate,
            "scrap_gate_v10_count": len(gate_v10),
            "contention_results": cont_results,
            "contention_wall_s": round(cont_wall, 4),
            "heat_unregistered": heat_bad,
            "heat_registered": heat_ok,
            "trace_t10": {k: t10[k] for k in ("id", "preview_ok", "spindle_id", "tooth_count")},
        })
    return snap


# ---------------------------------------------------------------------------
# Phase B — 独立压测服务器
# ---------------------------------------------------------------------------

def phase_stress() -> dict[str, Any]:
    print(f"\n================ Phase B 升册压测（独立服 :{STRESS_PORT}）================")
    tmp_dir = Path(tempfile.mkdtemp(prefix="xl10_stress_"))
    db_file = tmp_dir / "stress.sqlite"
    env = os.environ.copy()
    env["XORLOOM_DB"] = str(db_file)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "xorloom.app:app",
         "--app-dir", str(ROOT / "backend"), "--host", "127.0.0.1",
         "--port", str(STRESS_PORT), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    report: dict[str, Any] = {"db": str(db_file), "tmp_dir": str(tmp_dir)}
    try:
        base = f"http://127.0.0.1:{STRESS_PORT}"
        up = False
        with httpx.Client(base_url=base, timeout=5.0) as probe:
            for _ in range(80):
                try:
                    if probe.get("/health").status_code == 200:
                        up = True
                        break
                except Exception:  # noqa: BLE001
                    time.sleep(0.5)
        check("压测服务器启动", up, f"port={STRESS_PORT}")
        if not up:
            out = proc.stdout.read(4000).decode(errors="replace") if proc.stdout else ""
            report["server_log_tail"] = out
            return report

        with httpx.Client(base_url=base, timeout=30.0, limits=STRESS_LIMITS) as http:
            token = login(http)
            H = {"X-Xorloom-Token": token}

            # 登记 32 个压测版本。
            for v in range(8000, 8032):
                r = http.post("/api/versions", headers=H,
                              json={"version": v, "label": f"压测v{v}", "registered": True})
                assert r.status_code == 200, r.text

            f0 = sql_count(str(db_file), "SELECT COUNT(*) c FROM formal_cuts")
            scrap0 = sql_count(str(db_file),
                               "SELECT COUNT(*) c FROM scrap_blocks WHERE reason_code='version_unregistered'")

            def reject_wave(n: int, book_prefix: str) -> tuple[list[dict], dict[str, Any], float]:
                def reject_one(i: int) -> dict:
                    r = http.post("/api/spindle/formal/propose", headers=H, json={
                        "trace_id": 1, "book_no": f"{book_prefix}-{i:04d}", "version": UNREG_V,
                        "shift_code": SHIFT, "loom_id": 3,
                    })
                    try:
                        body = r.json()
                    except ValueError:
                        body = {}
                    return {"status": r.status_code, "reason": body.get("reason")}

                results, lats, wall = run_concurrent(n, reject_one)
                ls = sorted(lats)
                stats = {
                    "n": n, "wall_s": round(wall, 3),
                    "p50_ms": round(statistics.median(lats), 1),
                    "p95_ms": round(percentile(ls, 0.95), 1),
                    "p99_ms": round(percentile(ls, 0.99), 1),
                    "max_ms": round(max(lats), 1),
                    "bad": sum(1 for x in results
                               if x.get("status") != 409 or x.get("reason") != "version_unregistered"
                               or "_exc" in x),
                }
                return results, stats, wall

            # B1：64 并发未登记拒写 —— 预算化 SLA 档。
            r1, stats1, wall1 = reject_wave(BUDGET["reject_sla_n"], "STRESS-RJ-SLA")
            report["reject_sla"] = stats1
            print("  reject SLA:", json.dumps(stats1, ensure_ascii=False))
            check("压测B1 零失败：64 个未登记升册全部 409/version_unregistered",
                  stats1["bad"] == 0, f"bad={stats1['bad']}")
            f1 = sql_count(str(db_file), "SELECT COUNT(*) c FROM formal_cuts")
            scrap1 = sql_count(str(db_file),
                               "SELECT COUNT(*) c FROM scrap_blocks WHERE reason_code='version_unregistered'")
            check("压测B1 正式行零增", f1 == f0, f"formal {f0} -> {f1}")
            check("压测B1 每条拒写均落废块匣拦截", scrap1 - scrap0 == BUDGET["reject_sla_n"],
                  f"scrap delta={scrap1 - scrap0}")
            check("预算B1 p95 ≤ %.0fms" % BUDGET["reject_p95_ms"],
                  stats1["p95_ms"] <= BUDGET["reject_p95_ms"], f"p95={stats1['p95_ms']}ms")
            check("预算B1 p99 ≤ %.0fms" % BUDGET["reject_p99_ms"],
                  stats1["p99_ms"] <= BUDGET["reject_p99_ms"], f"p99={stats1['p99_ms']}ms")
            check("预算B1 墙钟 ≤ %.0fs" % BUDGET["reject_wall_s"],
                  wall1 <= BUDGET["reject_wall_s"], f"wall={wall1:.2f}s")

            # B1b：200 并发突发拒写 —— 零失败 + 墙钟/尾延迟宽松上限（饱和耐力档）。
            r1b, stats1b, wall1b = reject_wave(BUDGET["reject_burst_n"], "STRESS-RJ-BURST")
            report["reject_burst"] = stats1b
            print("  reject burst:", json.dumps(stats1b, ensure_ascii=False))
            check("压测B1b 零失败：200 突发未登记升册全部硬拒", stats1b["bad"] == 0,
                  f"bad={stats1b['bad']}")
            f1b = sql_count(str(db_file), "SELECT COUNT(*) c FROM formal_cuts")
            scrap1b = sql_count(str(db_file),
                                "SELECT COUNT(*) c FROM scrap_blocks WHERE reason_code='version_unregistered'")
            check("压测B1b 突发后正式行仍零增", f1b == f0, f"formal={f1b}")
            check("压测B1b 200 条拒写全部入废块匣",
                  scrap1b - scrap0 == BUDGET["reject_sla_n"] + BUDGET["reject_burst_n"],
                  f"scrap total delta={scrap1b - scrap0}")
            check("预算B1b 突发墙钟 ≤ %.0fs" % BUDGET["reject_burst_wall_s"],
                  wall1b <= BUDGET["reject_burst_wall_s"], f"wall={wall1b:.2f}s")
            check("预算B1b 突发 p95 ≤ %.0fms（防病理卡顿）" % BUDGET["reject_burst_p95_ms"],
                  stats1b["p95_ms"] <= BUDGET["reject_burst_p95_ms"], f"p95={stats1b['p95_ms']}ms")

            # B2：128 并发已登记升册风暴（唯一 claim_key）。
            n2 = BUDGET["promote_storm_n"]

            def promote_one(i: int) -> dict:
                v = 8000 + (i % 32)
                r = http.post("/api/spindle/formal/propose", headers=H, json={
                    "trace_id": 1, "book_no": f"STORM-BOOK-{i:04d}", "version": v,
                    "shift_code": SHIFT, "loom_id": 1 + (i % 2),
                    "claim_key": f"live-storm-claim-{i:04d}",
                })
                body = r.json() if r.content else {}
                return {"status": r.status_code, "ok": body.get("ok"), "formal_id": body.get("formal_id")}

            r2, lat2, wall2 = run_concurrent(n2, promote_one)
            ok_promote = all(x["status"] == 200 and x["ok"] is True and "_exc" not in x for x in r2)
            stats2 = {
                "n": n2, "wall_s": round(wall2, 3),
                "p50_ms": round(statistics.median(lat2), 1),
                "p95_ms": round(percentile(sorted(lat2), 0.95), 1),
                "p99_ms": round(percentile(sorted(lat2), 0.99), 1),
                "max_ms": round(max(lat2), 1),
                "failures": sum(1 for x in r2 if not (x["status"] == 200 and x["ok"] is True)),
                "distinct_formal_ids": len({x.get("formal_id") for x in r2 if x.get("formal_id")}),
            }
            report["promote_storm"] = stats2
            print("  promote storm:", json.dumps(stats2, ensure_ascii=False))
            check("压测B2 零失败：128 个已登记升册全部 200 成功", ok_promote,
                  f"failures={stats2['failures']}")
            f2 = sql_count(str(db_file), "SELECT COUNT(*) c FROM formal_cuts")
            check("压测B2 正式行恰好 +128 且 formal_id 全唯一",
                  f2 - f1 == n2 and stats2["distinct_formal_ids"] == n2,
                  f"formal {f1} -> {f2}, distinct_ids={stats2['distinct_formal_ids']}")
            check("预算B2 p95 ≤ %.0fms" % BUDGET["promote_p95_ms"],
                  stats2["p95_ms"] <= BUDGET["promote_p95_ms"], f"p95={stats2['p95_ms']}ms")
            check("预算B2 墙钟 ≤ %.0fs" % BUDGET["promote_wall_s"],
                  wall2 <= BUDGET["promote_wall_s"], f"wall={wall2:.2f}s")

            # B3：32 织机同一 claim_key 争用同一已登记版本。
            n3 = BUDGET["claim_contend_n"]
            claim = "live-same-claim-8031"

            def claim_one(_i: int) -> dict:
                r = http.post("/api/spindle/formal/propose", headers=H, json={
                    "trace_id": 1, "book_no": "LIVE-SAME-CLAIM-8031", "version": 8031,
                    "shift_code": SHIFT, "loom_id": 2, "claim_key": claim,
                })
                body = r.json() if r.content else {}
                return {"status": r.status_code, "reason": body.get("reason"), "ok": body.get("ok")}

            r3, lat3, wall3 = run_concurrent(n3, claim_one)
            winners = [x for x in r3 if x["status"] == 200 and x["ok"] is True]
            dupes = [x for x in r3 if x["reason"] == "promotion_claim_duplicate"]
            stats3 = {"n": n3, "wall_s": round(wall3, 3),
                      "p95_ms": round(percentile(sorted(lat3), 0.95), 1),
                      "winners": len(winners), "duplicates": len(dupes)}
            report["claim_contention"] = stats3
            print("  claim contention:", json.dumps(stats3, ensure_ascii=False))
            check("压测B3 同主张 32 争用：恰好 1 个晋升成功", len(winners) == 1, f"winners={len(winners)}")
            check("压测B3 其余 31 个幂等拒绝且无 5xx/异常",
                  len(dupes) == n3 - 1
                  and all(x["status"] == 409 and x.get("reason") == "promotion_claim_duplicate"
                          for x in r3 if not (x["status"] == 200 and x.get("ok") is True))
                  and all("_exc" not in x for x in r3)
                  and all(x["status"] < 500 for x in r3),
                  f"dupes={len(dupes)} statuses={sorted({x['status'] for x in r3})}")
            f3 = sql_count(str(db_file), "SELECT COUNT(*) c FROM formal_cuts")
            check("压测B3 正式行仅 +1", f3 - f2 == 1, f"formal {f2} -> {f3}")

            report["final_formal_count"] = f3
            report["final_gate_decisions"] = sql_count(
                str(db_file), "SELECT COUNT(*) c FROM version_gate_decisions")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        report["server_stopped"] = True
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo-url", default="http://127.0.0.1:14920")
    ap.add_argument("--demo-db", default=str(ROOT / "data" / "xorloom.sqlite"))
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    snap = phase_demo(args.demo_url, args.demo_db)
    stress = phase_stress()

    passed = sum(1 for c in CHECKS if c["ok"])
    failed = sum(1 for c in CHECKS if not c["ok"])
    report = {"task": "xorloom-10", "path": "A-hard-reject", "shift": SHIFT,
              "unregistered_version": UNREG_V, "passed": passed, "failed": failed,
              "checks": CHECKS, "demo_snapshot": snap, "stress": stress, "budget": BUDGET}
    (OUT_DIR / "xorloom10_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "demo_snapshot.json").write_text(
        json.dumps(snap, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = ["# xorloom-10 验收 + 压测报告（甲路径：未登记禁升册）", "",
          f"- 班次：`{SHIFT}`　未登记版本戳：`v{UNREG_V}`",
          f"- 检查项：**{passed} 通过 / {failed} 失败**", ""]
    md.append("## 检查结果")
    for c in CHECKS:
        md.append(f"- {'✅' if c['ok'] else '❌'} {c['name']}" + (f"　`{c['detail']}`" if c["detail"] else ""))
    md.append("\n## 压测耗时（真实 HTTP）")
    for key, title in [("reject_sla", "64 并发未登记拒写 SLA 档"),
                       ("reject_burst", "200 并发未登记拒写突发档"),
                       ("promote_storm", "128 并发已登记升册风暴"),
                       ("claim_contention", "32 同主张争用")]:
        s = stress.get(key)
        if s:
            md.append(f"- **{title}**：`{json.dumps(s, ensure_ascii=False)}`")
    md.append("\n预算：" + json.dumps(BUDGET, ensure_ascii=False))
    (OUT_DIR / "xorloom10_report.md").write_text("\n".join(md), encoding="utf-8")

    print(f"\n================ 汇总：{passed} passed, {failed} failed ================")
    print(f"报告：{OUT_DIR / 'xorloom10_report.md'}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
