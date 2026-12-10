# xorloom-10 验收 + 压测报告（甲路径：未登记禁升册）

- 班次：`LOOM-VER-3`　未登记版本戳：`v10`
- 检查项：**48 通过 / 0 失败**

## 检查结果
- ✅ 健康检查 /health　`{"status":"ok","service":"xorloom","port":14911}`
- ✅ 登录面：错误口令被拒(403)　`status=403`
- ✅ 登录面：loom01 登录并取回身份　`{'username': 'loom01', 'display_name': '主轴织工'}`
- ✅ 未带令牌访问正式册被拒(401)　`status=401`
- ✅ 首页包含可见页面文案：正式切削册
- ✅ 首页包含可见页面文案：废块匣
- ✅ 首页包含可见页面文案：温升内存板
- ✅ 首页包含可见页面文案：切削迹预览
- ✅ 首页包含可见页面文案：登录
- ✅ 本地化 Vue 资源可访问　`200 157924B`
- ✅ 版本登记面：v10 当前不是有效登记　`registry={1: True, 2: True, 3: True}`
- ✅ 版本登记面：种子 v1/v2/v3 已登记
- ✅ 已登记 v2 正规升册成功(200)　`200 {"ok":true,"decision":"allowed","formal_id":1,"status":"promoted","version":2,"version_registered":true,"claim_key":"demo-loom-ver-3-v2-formal","gate_decision_i`
- ✅ 切削迹预览面：v10 帧被同源判 version_unregistered　`parse_ok=False reasons=['version_unregistered']`
- ✅ 最新迹即 v10 废迹且 preview_ok=0　`trace_id=2`
- ✅ 争用：两台织机的未登记升册均被 409 硬拒　`[{"status": 409, "body": {"ok": false, "decision": "rejected", "error": "version_unregistered", "reason": "version_unregistered", "version": 10, "shift_code": "LOOM-VER-3", "trace_id": 2, "book_no": "FC-LOOM-VER-3-XORLOOM10", "scrap_id": 4, "gate_decision_id": 3, "reject_lit": true, "message": "黑匣版本未登记，版本门拒写：正式切削册零增，拦截已入废块匣"}}, {"status": 409, "body": {"ok": false, "decision": "rejected", "error":`
- ✅ 甲路径 canonical：LOOM-VER-3/v10 升册返回 409　`409 {"ok":false,"decision":"rejected","error":"version_unregistered","reason":"version_unregistered","version":10,"shift_code":"LOOM-VER-3","trace_id":2,"book_no":"FC-LOOM-VER-3-XORLOOM10","scrap_id":5,"g`
- ✅ 甲路径 canonical：响应 ok=false 且 reason=version_unregistered　`{"ok": false, "decision": "rejected", "error": "version_unregistered", "reason": "version_unregistered", "version": 10, "shift_code": "LOOM-VER-3", "trace_id": 2, "book_no": "FC-LOOM-VER-3-XORLOOM10", "scrap_id": 5, "gate_decision_id": 4, "reject_lit": true, "message": "黑匣版本未登记，版本门拒写：正式切削册零增，拦截已入废块匣`
- ✅ 正式行零增（仅此前 1 条已登记 v2 示范行）　`before=0 after=1`
- ✅ 册内版本面：formal_cuts 不存在任何 v10 行　`[]`
- ✅ 册内版本面与登记簿同源（每行标注 == blackbox_versions）　`[[1, 2, true]]`
- ✅ 册内版本面：v2 示范行标注已登记/可入账　`{'id': 1, 'trace_id': 1, 'book_no': 'FC-LOOM-VER-3-V2-在册示范', 'version': 2, 'status': 'promoted', 'promoted_at': '2026-12-09 17:37:11', 'shift_code': 'LOOM-VER-3', 'loom_id': 1, 'actor': 'loom01', 'claim_key': 'demo-loom-ver-3-v2-formal', 'version_registered': True, 'registration_status': 'registered', 'book_valid': True}`
- ✅ 废块匣：canonical 拦截记录存在且明细含 LOOM-VER-3/v10　`scrap_id=5`
- ✅ 废块匣：争用+canonical 共留下至少 3 条升册门拦截　`gate_v10_records=3`
- ✅ 版本登记面→门闸：拒写灯锁存点亮　`reject_count=3`
- ✅ 门闸最近一次拒写定格为 canonical LOOM-VER-3/v10　`{"id": 4, "decided_at": "2026-12-09 17:37:12", "shift_code": "LOOM-VER-3", "actor": "loom01", "loom_id": 3, "version": 10, "trace_id": 2, "book_no": "FC-LOOM-VER-3-XORLOOM10", "decision": "reject", "reason_code": "version_unregistered", "detail": "{\"stage\": \"promotion_version_gate\", \"shift_code`
- ✅ 温升板：v10 低温但齐套判定为红（阻断原因 version_unregistered）　`{"id": 2, "loom_id": 3, "mem_kb": 64, "threshold_kb": 1024, "thermal_ok": true, "version": 10, "version_registered": false, "kit_green": false, "kit_ready": false, "blocked_reason": "version_unregistered", "xor_digest_hex": "00000000000000000000000000000000"}`
- ✅ 温升板读侧同源：板行 kit_green=0 且 version_registered=false
- ✅ 温升板：已登记 v2 + 低温 => 齐套绿　`{"id": 3, "loom_id": 1, "mem_kb": 128, "threshold_kb": 1024, "thermal_ok": true, "version": 2, "version_registered": true, "kit_green": true, "kit_ready": true, "blocked_reason": null, "xor_digest_hex": ""}`
- ✅ 压测服务器启动　`port=14921`
- ✅ 压测B1 零失败：64 个未登记升册全部 409/version_unregistered　`bad=0`
- ✅ 压测B1 正式行零增　`formal 0 -> 0`
- ✅ 压测B1 每条拒写均落废块匣拦截　`scrap delta=64`
- ✅ 预算B1 p95 ≤ 800ms　`p95=327.3ms`
- ✅ 预算B1 p99 ≤ 1500ms　`p99=355.1ms`
- ✅ 预算B1 墙钟 ≤ 10s　`wall=0.44s`
- ✅ 压测B1b 零失败：200 突发未登记升册全部硬拒　`bad=0`
- ✅ 压测B1b 突发后正式行仍零增　`formal=0`
- ✅ 压测B1b 200 条拒写全部入废块匣　`scrap total delta=264`
- ✅ 预算B1b 突发墙钟 ≤ 15s　`wall=1.23s`
- ✅ 预算B1b 突发 p95 ≤ 3000ms（防病理卡顿）　`p95=1072.0ms`
- ✅ 压测B2 零失败：128 个已登记升册全部 200 成功　`failures=0`
- ✅ 压测B2 正式行恰好 +128 且 formal_id 全唯一　`formal 0 -> 128, distinct_ids=128`
- ✅ 预算B2 p95 ≤ 1000ms　`p95=642.5ms`
- ✅ 预算B2 墙钟 ≤ 20s　`wall=0.76s`
- ✅ 压测B3 同主张 32 争用：恰好 1 个晋升成功　`winners=1`
- ✅ 压测B3 其余 31 个幂等拒绝且无 5xx/异常　`dupes=31 statuses=[200, 409]`
- ✅ 压测B3 正式行仅 +1　`formal 128 -> 129`

## 压测耗时（真实 HTTP）
- **64 并发未登记拒写 SLA 档**：`{"n": 64, "wall_s": 0.438, "p50_ms": 246.0, "p95_ms": 327.3, "p99_ms": 355.1, "max_ms": 386.6, "bad": 0}`
- **200 并发未登记拒写突发档**：`{"n": 200, "wall_s": 1.231, "p50_ms": 886.2, "p95_ms": 1072.0, "p99_ms": 1106.7, "max_ms": 1111.3, "bad": 0}`
- **128 并发已登记升册风暴**：`{"n": 128, "wall_s": 0.757, "p50_ms": 461.0, "p95_ms": 642.5, "p99_ms": 664.4, "max_ms": 678.8, "failures": 0, "distinct_formal_ids": 128}`
- **32 同主张争用**：`{"n": 32, "wall_s": 0.49, "p95_ms": 462.9, "winners": 1, "duplicates": 31}`

预算：{"reject_sla_n": 64, "reject_p95_ms": 800.0, "reject_p99_ms": 1500.0, "reject_wall_s": 10.0, "reject_burst_n": 200, "reject_burst_wall_s": 15.0, "reject_burst_p95_ms": 3000.0, "promote_storm_n": 128, "promote_p95_ms": 1000.0, "promote_wall_s": 20.0, "claim_contend_n": 32}