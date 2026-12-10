# Xorloom（45）— 数控主轴黑匣

**所属领域**：系统与存储  
**子方向**：畸形字节流对抗编解码（定长梳状块 COMB + 异或校验带）

## 启动

```bash
docker compose up -d --build
```

浏览器访问 [http://127.0.0.1:14920](http://127.0.0.1:14920)  
默认账号：`loom01` / `loom01`

本地开发（免容器）：

```bash
pip install -r requirements.txt
set XORLOOM_DB=data/xorloom.sqlite
uvicorn xorloom.app:app --app-dir backend --reload --port 14911
```

## 页面

登录、梳状块投喂、切削迹预览、正式切削册、废块匣、温升内存板

## 测试

```bash
pytest -q
```

## 帧机理

固定宽度 COMB 头（32 字节）+ 定宽 TOTH 齿记录；末字节为异或校验带。  
非 TLV、非 SLIP/COBS、非分片位图。十五刀见 `CUTS.md`。

## xorloom-10：黑匣版本未登记禁升册（主链路，甲路径硬拒）

任务编号 `xorloom-10` 对应第 10 刀 `version_unregistered`，并收口第 13 刀争用与第 15 刀温升假绿。
**只走甲路径**：未登记黑匣版本一律不得升册——正式行零增、版本门拒写灯点亮、拦截入废块匣；不设草稿入账分支。

### 唯一登记事实源（三表面同源）

`blackbox_versions` 表是版本登记的唯一事实源，以下四面全部经 `xorloom.spindle.version_gate` 读同一份数据：

| 面 | 触点 | 行为 |
| --- | --- | --- |
| 版本登记面 | `GET/POST /api/versions`、`GET /api/spindle/version-gate` | 登记簿读写、门闸判定流水、拒写灯锁存/消灯 |
| 升册动作面 | `POST /api/spindle/formal/propose` → `formal_book.propose_book` | 单事务 `BEGIN IMMEDIATE` 内过版本门；未登记返回 409、不写 `formal_cuts`，同事务写 `scrap_blocks(version_unregistered)` + `version_gate_decisions` + 点亮 `gate_state` 拒写灯 |
| 册内版本面 | `GET /api/spindle/formal` | 每行用登记簿实时加盖 `version_registered/registration_status/book_valid`，未登记行红色标注 |
| 温升内存板 | `POST/GET /api/heat/*` | 齐套 `kit_ready = 温升在阈 ∧ 版本已登记`；未登记版本即使低温也 `kit_green=0`（现象乙假绿消除） |
| 切削迹预览 | COMB 帧解析 `parse_comb_buffer(registered_versions=...)` | 投喂链路传入登记簿实时集合；种子迹与投喂迹同一 `build_trace_from_feed` 构建，帧版本可一键带入升册表单 |

并发安全：写事务立即取 SQLite 写锁 + `busy_timeout` + WAL；可选 `claim_key` 经 `promotion_claims` 主键与 `formal_cuts` 部分唯一索引保证同一主张并发只成一行。
旧实现 `is_version_allowed` 在「常量集合有、表里无行」时返回 True 的分叉漏洞已删除——查无此版即未登记。

### 复现条件（与任务书一致）

班次 `LOOM-VER-3`、版本戳 `v10`（种子只登记 1/2/3）未登记，升册前正式行数已知：

```bash
# 1) 启动（默认 http://127.0.0.1:14920，账号 loom01/loom01）
pip install -r requirements.txt
XORLOOM_DB=data/xorloom.sqlite python -m uvicorn xorloom.app:app --app-dir backend --port 14920
# 2) 一键端到端验收 + 压测（48 项检查；会自起 14921 压测服）
python scripts/verify_xorloom10.py
# 3) 真实浏览器五页面截图（需 Playwright + Chromium；容器缺系统库时见脚本头 LD_LIBRARY_PATH 说明）
python scripts/screenshot_pages.py
# 4) 单元/集成/并发压测（35 项）
pytest -q
```

页面：登录 → 正式切削册（门闸灯/登记簿/升册表单/册内标注）、废块匣、温升内存板、切削迹预览、梳状块投喂。
验收产物在 `verify-output/`：`xorloom10_report.md/json`（48 项）、`pytest_final.log`（35 passed）、
`pytest_stress_timings.log`、`ui_jsdom_check.json`（27/27 DOM 交互、0 JS 错误）、`screenshots/`、
`baseline_before_fix.txt`（修复前失败现象基线）。

### 压测预算（真实 HTTP，零失败硬指标）

| 档 | 并发/数量 | 结果（定稿运行，详见 `verify-output/xorloom10_report.md`） | 预算 |
| --- | --- | --- | --- |
| 未登记拒写 SLA | 64 线程同抢 v10 | 0 失败、正式行 0 增、64 条拦截；p95 327ms、p99 355ms、墙钟 0.44s | p95≤800ms、p99≤1500ms、墙钟≤10s |
| 未登记拒写突发 | 200 线程 | 0 失败、正式行 0 增、200 条拦截；p95 1072ms、墙钟 1.23s | p95≤3000ms、墙钟≤15s |
| 已登记升册风暴 | 128 唯一主张 | 128 成功、128 唯一正式行；p95 643ms、墙钟 0.76s | p95≤1000ms、墙钟≤20s |
| 同主张争用 | 32 织机同 claim_key | 恰好 1 胜、31 幂等拒绝、正式行 +1；p95 463ms | 零 5xx |

`pytest -q` 含 `tests/test_xorloom10_gate.py`（三表面同源）与 `tests/test_xorloom10_stress.py`
（服务层 64/128/16 并发 + 套件内 uvicorn/httpx 48 并发真实 HTTP 压测，带耗时断言），共 35 项全绿。
