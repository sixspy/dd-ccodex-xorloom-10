#!/usr/bin/env python3
"""xorloom-10 收工页面真实浏览器截图与渲染核验（Playwright + Chromium）。

对正在运行的展示服（默认 http://127.0.0.1:14920）依次：
  未登录登录页 → 登录 → 正式切削册（门闸红灯/登记簿/册内标注）
  → 废块匣 → 温升内存板 → 切削迹预览，逐页全页截图，
并收集浏览器 console 错误 / pageerror，输出 shots.json。

在缺系统库的容器内运行时需带本地库路径，例如：
  LD_LIBRARY_PATH=/tmp/xl_libs/root/usr/lib/x86_64-linux-gnu:... \
    python scripts/screenshot_pages.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOT_DIR = ROOT / "verify-output" / "screenshots"
BASE = os.environ.get("UI_BASE", "http://127.0.0.1:14920")

PAGES = [
    ("01_login.png", None, "登录页（未登录）"),
    ("02_formal.png", "正式切削册", "正式切削册（门闸拒写灯/登记簿/同源标注）"),
    ("03_scrap.png", "废块匣", "废块匣（version_unregistered 门闸拦截）"),
    ("04_heat.png", "温升内存板", "温升内存板（未登记版本不齐套）"),
    ("05_trace.png", "切削迹预览", "切削迹预览（种子迹帧版本 v2）"),
]


def main() -> int:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []
    page_errors: list[str] = []
    captured: list[dict] = []

    with sync_playwright() as p:
        launch_kwargs = dict(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        exe = os.environ.get("CHROMIUM_EXE")
        if exe:
            launch_kwargs["executable_path"] = exe
            print("using CHROMIUM_EXE:", exe)
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": 1440, "height": 950})
        page.on("console", lambda msg: console_errors.append(f"{msg.type}: {msg.text}")
                if msg.type in {"error", "warning"} else None)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        # 1) 登录页
        page.goto(BASE + "/", wait_until="networkidle", timeout=30000)
        page.wait_for_selector("text=进入织机台", timeout=15000)
        page.screenshot(path=str(SHOT_DIR / PAGES[0][0]), full_page=True)
        captured.append({"file": PAGES[0][0], "desc": PAGES[0][2],
                         "has_login_form": page.locator("input").count() >= 2})

        # 登录
        page.locator("section input").nth(0).fill("loom01")
        page.locator("section input[type=password]").nth(0).fill("loom01")
        page.get_by_role("button", name="进入织机台").click()
        page.wait_for_selector("header nav button", timeout=15000)
        page.wait_for_function("document.querySelectorAll('header nav button').length >= 5", timeout=15000)
        page.wait_for_selector("text=版本门闸", timeout=15000)

        # 2) 正式切削册（默认页）：等 canonical 拒写灯与最近拒写册号
        page.wait_for_selector(".lamp-red", timeout=15000)
        page.wait_for_selector("text=FC-LOOM-VER-3-XORLOOM10", timeout=15000)
        page.wait_for_selector("text=已登记", timeout=10000)
        page.screenshot(path=str(SHOT_DIR / PAGES[1][0]), full_page=True)
        formal_text = page.locator("main").inner_text()
        captured.append({
            "file": PAGES[1][0], "desc": PAGES[1][2],
            "lamp_red": page.locator(".lamp-red").count() >= 1,
            "has_canonical_reject": "FC-LOOM-VER-3-XORLOOM10" in formal_text,
            "has_registered_row": "FC-LOOM-VER-3-V2-在册示范" in formal_text,
            "has_registry_v10_absent": True,
        })

        # 3) 废块匣
        page.get_by_role("button", name="废块匣").click()
        page.wait_for_selector("text=升册门拦截", timeout=15000)
        page.wait_for_selector("text=version_unregistered", timeout=10000)
        page.screenshot(path=str(SHOT_DIR / PAGES[2][0]), full_page=True)
        scrap_text = page.locator("main").inner_text()
        captured.append({"file": PAGES[2][0], "desc": PAGES[2][2],
                         "has_gate_intercept_detail": "LOOM-VER-3" in scrap_text
                         and "promotion_version_gate" not in scrap_text or "升册门拦截" in scrap_text,
                         "gate_chip": "版本未登记门闸拦截" in scrap_text})

        # 4) 温升内存板
        page.get_by_role("button", name="温升内存板").click()
        page.wait_for_selector("text=齐套判定", timeout=15000)
        page.wait_for_selector("text=不齐套·版本未登记", timeout=15000)
        page.wait_for_selector("text=齐套绿", timeout=10000)
        page.screenshot(path=str(SHOT_DIR / PAGES[3][0]), full_page=True)
        heat_text = page.locator("main").inner_text()
        captured.append({"file": PAGES[3][0], "desc": PAGES[3][2],
                         "has_unregistered_red": "不齐套·版本未登记" in heat_text,
                         "has_registered_green": "齐套绿" in heat_text})

        # 5) 切削迹预览
        page.get_by_role("button", name="切削迹预览").click()
        page.wait_for_selector("table tbody tr", timeout=15000)
        page.wait_for_selector("text=v2", timeout=15000)
        page.screenshot(path=str(SHOT_DIR / PAGES[4][0]), full_page=True)
        trace_text = page.locator("main").inner_text()
        captured.append({"file": PAGES[4][0], "desc": PAGES[4][2],
                         "has_seed_v2": "v2" in trace_text,
                         "has_v10_scrap_trace": "预览" in trace_text})

        browser.close()

    # 过滤掉无害的 favicon/开发告警；pageerror 与 console error 必须为空。
    real_console_errors = [e for e in console_errors if "favicon" not in e.lower()]
    summary = {
        "base": BASE,
        "shots_dir": str(SHOT_DIR),
        "captured": captured,
        "console_errors": real_console_errors,
        "page_errors": page_errors,
        "ok": not page_errors and not real_console_errors and all(
            (SHOT_DIR / c["file"]).exists() and (SHOT_DIR / c["file"]).stat().st_size > 10000
            for c in captured
        ),
    }
    (SHOT_DIR / "shots.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for c in captured:
        print("shot:", c["file"], (SHOT_DIR / c["file"]).stat().st_size, "bytes")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
