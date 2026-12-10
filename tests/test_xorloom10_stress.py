"""xorloom-10 升册压测与争用验收（任务硬指标：压测零失败且耗时在预算内）。

三层并发证据：
1. 服务层 64 线程同抢一个未登记版本 -> 全部硬拒、正式行零增、每条拦截入废块匣；
2. 已登记版本 128 次并发升册（各自唯一主张）-> 全部成功、正式行恰好 +128；
3. 16 织机同一 claim_key 争用 -> 恰好一条正式行，其余幂等拒绝（第 13 刀语义）。

真实 HTTP 栈（uvicorn + httpx）的压测由 scripts/verify_xorloom10.py 对运行中的
服务执行并产出 verify-output/xorloom10_report.json；本文件还内嵌一个
uvicorn 线程级 HTTP 压测，使 ``pytest -q`` 本身包含零失败压测。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable

import pytest

from xorloom import db
from xorloom.auth import ensure_default_user
from xorloom.comb.parser import build_header_bytes, build_tooth_record
from xorloom.loom import feed_service
from xorloom.spindle import formal_book, version_gate

UNREG_V = 10

# 预算（本机/容器内 localhost 的宽松上界；严格 HTTP SLA 由
# scripts/verify_xorloom10.py 的 64 并发档（p95<=800ms）执行并出报告）。
BUDGET_WALL_S = 30.0
BUDGET_P95_MS = 2000.0


@pytest.fixture
def fresh_db(monkeypatch, tmp_path):
    db_file = tmp_path / "xorloom10_stress.sqlite"
    monkeypatch.setenv("XORLOOM_DB", str(db_file))
    db.init_schema()
    conn = db.connect()
    ensure_default_user(conn)
    for ver, label in [(1, "黑匣v1"), (2, "黑匣v2"), (3, "黑匣v3")]:
        version_gate.upsert_version(ver, label, True, conn=conn)
    conn.commit()
    conn.close()

    bw = 48
    stream = build_header_bytes(2, bw, 9011) + build_tooth_record(bw, 1, 3, b"STRESS")
    fed = feed_service.ingest_hex_label("X10 压测共用绿迹", stream.hex())
    assert fed["parse_ok"] is True
    conn = db.connect()
    trace_id = int(conn.execute("SELECT MAX(id) AS m FROM cut_traces").fetchone()["m"])
    conn.close()
    return str(db_file), trace_id


def _run_threads(fn: Callable[[int], Any], n: int):
    """n 个真实线程在同一 Barrier(n) 上同时放行，返回结果/每调用耗时/墙钟/p95。

    不能用有界线程池 + Barrier(n)：池线程数 < n 时，先运行的任务在屏障上
    等不齐 n 方，其余任务又排不进池，会自死锁。
    """
    results: list[Any] = [None] * n
    lat_ms: list[float] = [0.0] * n
    barrier = threading.Barrier(n)

    def worker(i: int) -> None:
        barrier.wait()  # 所有线程就绪后同一瞬间放行，最大化争用
        t0 = time.perf_counter()
        try:
            results[i] = fn(i)
        except Exception as exc:  # noqa: BLE001
            results[i] = {"_exc": f"{type(exc).__name__}: {exc}"}
        lat_ms[i] = (time.perf_counter() - t0) * 1000.0

    threads = [threading.Thread(target=worker, args=(i,), name=f"xl10-stress-{i}", daemon=True)
               for i in range(n)]
    wall0 = time.perf_counter()
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=60)
    wall_s = time.perf_counter() - wall0
    ordered = sorted(lat_ms)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
    return results, lat_ms, wall_s, p95


def _formal_count() -> int:
    return formal_book.count_formal_rows()


def _gate_scrap_count() -> int:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT detail FROM scrap_blocks WHERE reason_code='version_unregistered'"
        ).fetchall()
        return sum(
            1 for r in rows
            if json.loads(r["detail"] or "{}").get("stage") == "promotion_version_gate"
        )
    finally:
        conn.close()


def test_unregistered_contention_all_rejected_zero_rows(fresh_db):
    _db, trace_id = fresh_db
    n = 64
    before = _formal_count()
    scrap_before = _gate_scrap_count()

    def promote(_i: int) -> dict:
        return formal_book.propose_book(
            trace_id, f"STRESS-CONTEND-UNREG-{_i:03d}", UNREG_V,
            shift_code="LOOM-VER-3", loom_id=3, actor="stress-loom",
        )

    results, lat, wall_s, p95 = _run_threads(promote, n)

    failures = [r for r in results if not (isinstance(r, dict) and r.get("ok") is False
                                           and r.get("reason") == "version_unregistered"
                                           and r.get("http_status") == 409)]
    assert not failures, f"存在未按硬拒处理的并发结果: {failures[:3]}"
    assert all("_exc" not in r for r in results if isinstance(r, dict))
    assert _formal_count() == before, "争用后正式册出现了未登记版本行"
    assert _gate_scrap_count() - scrap_before == n, "每次拒写都必须有一条废块匣拦截记录"

    print(f"\n[unregistered contention] n={n} wall={wall_s:.3f}s p95={p95:.1f}ms "
          f"max={max(lat):.1f}ms")
    assert wall_s <= BUDGET_WALL_S, f"压测总耗时 {wall_s:.2f}s 超出预算 {BUDGET_WALL_S}s"
    assert p95 <= BUDGET_P95_MS, f"p95 {p95:.1f}ms 超出预算 {BUDGET_P95_MS}ms"


def test_registered_promotion_storm_zero_failure(fresh_db):
    _db, trace_id = fresh_db
    n = 128
    for v in range(8000, 8032):
        version_gate.upsert_version(v, f"压测登记v{v}", True)
    before = _formal_count()

    def promote(i: int) -> dict:
        v = 8000 + (i % 32)
        return formal_book.propose_book(
            trace_id, f"STORM-BOOK-{i:04d}", v,
            shift_code="LOOM-VER-3", loom_id=1 + (i % 2), actor="stress-loom",
            claim_key=f"storm-claim-{i:04d}",
        )

    results, lat, wall_s, p95 = _run_threads(promote, n)
    failures = [r for r in results if not (isinstance(r, dict) and r.get("ok") is True)]
    assert not failures, f"已登记升册出现失败: {failures[:3]}"
    assert _formal_count() == before + n, "已登记压测正式行数量不符"

    print(f"\n[registered storm] n={n} wall={wall_s:.3f}s p95={p95:.1f}ms max={max(lat):.1f}ms")
    assert wall_s <= BUDGET_WALL_S * 2, f"压测总耗时 {wall_s:.2f}s 超出预算"
    assert p95 <= BUDGET_P95_MS


def test_same_claim_contention_exactly_one_row(fresh_db):
    _db, trace_id = fresh_db
    version_gate.upsert_version(8100, "争用同主张v8100", True)
    n = 16
    claim = "stress-same-claim-8100"
    before = _formal_count()

    def promote(_i: int) -> dict:
        return formal_book.propose_book(
            trace_id, "SAME-CLAIM-BOOK-8100", 8100,
            shift_code="LOOM-VER-3", loom_id=2, actor="contend-loom", claim_key=claim,
        )

    results, _lat, wall_s, p95 = _run_threads(promote, n)
    winners = [r for r in results if isinstance(r, dict) and r.get("ok") is True]
    duplicates = [r for r in results if isinstance(r, dict)
                  and r.get("reason") == "promotion_claim_duplicate"]
    assert len(winners) == 1, f"同一主张应有且仅有一个晋升成功，实际 {len(winners)}"
    assert len(duplicates) == n - 1, f"其余 {n - 1} 个应幂等拒绝，实际 {len(duplicates)}"
    assert _formal_count() == before + 1, "同主张争用导致正式册多行"
    print(f"\n[same claim contention] n={n} wall={wall_s:.3f}s p95={p95:.1f}ms "
          f"winners=1 duplicates={len(duplicates)}")


def test_http_uvicorn_concurrent_reject_stress(fresh_db):
    """真实 HTTP 栈（uvicorn 线程 + httpx 线程池）的未登记争用压测。"""
    import httpx
    import uvicorn

    from xorloom.app import create_app

    _db, trace_id = fresh_db
    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, name="xl10-uvicorn", daemon=True)
    server_thread.start()
    try:
        for _ in range(200):
            if getattr(server, "started", False):
                break
            time.sleep(0.05)
        assert server.started, "uvicorn 未在测试线程内启动"
        port = server.servers[0].sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"

        with httpx.Client(base_url=base, timeout=15.0) as http:
            login = http.post("/api/auth/login",
                              json={"username": "loom01", "password": "loom01"})
            assert login.status_code == 200
            headers = {"X-Xorloom-Token": login.json()["token"]}

            before = _formal_count()
            n = 48

            def http_promote(_i: int) -> dict:
                resp = http.post("/api/spindle/formal/propose", headers=headers, json={
                    "trace_id": trace_id,
                    "book_no": f"HTTP-CONTEND-{_i:03d}",
                    "version": UNREG_V,
                    "shift_code": "LOOM-VER-3",
                    "loom_id": 3,
                })
                return {"status": resp.status_code, "body": resp.json()}

            results, lat, wall_s, p95 = _run_threads(http_promote, n)

        assert all(r["status"] == 409 and r["body"]["reason"] == "version_unregistered"
                   for r in results), results[:2]
        assert _formal_count() == before
        print(f"\n[http uvicorn reject stress] n={n} wall={wall_s:.3f}s "
              f"http_p95={p95:.1f}ms http_max={max(lat):.1f}ms")
        assert wall_s <= BUDGET_WALL_S
        assert p95 <= BUDGET_P95_MS * 2
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)
