# 接口文档

服务默认 `http://127.0.0.1:8098`。所有响应为 JSON（CSV 接口除外），UTF-8。
交互式文档：服务起来后访问 `/docs`（Swagger UI），14 个接口按「系统 / 推理 / 随访 / 安全」分组。

本文档的字段可以**机器校验**，不用靠人肉核对：

```bash
python tools/verify_api_docs.py                          # 用 TestClient，不需要起服务
python tools/verify_api_docs.py --live http://IP:8098    # 打到运行中的服务
python tools/reset_demo.py                               # 校验会写一条记录，跑完恢复
```

## 鉴权

默认**关闭**。设 `AUTH_ENABLED=1` 后：

| 类别 | 接口 | 要求 |
|---|---|---|
| 开放 | `/api/healthz`、`/api/cases`、`/api/case/{c}/slice`、`/api/nodule/{c}` | 无需令牌 |
| 需登录 | 其余全部写接口 + `/api/audit`、`/api/nodules/export.csv` | `Authorization: Bearer <token>` |

```bash
TOKEN=$(curl -s -X POST localhost:8098/api/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"doctor","password":"demo1234"}' | python -c "import sys,json;print(json.load(sys.stdin)['token'])")
```

令牌 HS256，8 小时过期；角色 `doctor` / `admin`。

---

## 1. 健康检查

`GET /api/healthz（含 cache 字段，标明 Redis 缓存是否配置）`

```json
{"ok": true, "backend": "onnx", "model": "lung.onnx", "report": "template"}
```

`backend` 为 `onnx` 表示真模型在跑，`stub` 表示降级演示；`report` 为 `pangu` 或 `template`。
**演示时这一行就是"现在跑的是真东西"的证据。**

## 2. 演示病例

`GET /api/cases`

```json
{"cases": [{"case": "case1_high_malignant", "pid": "105742",
            "p_cal": 0.9406, "tier": "high", "label": 1}, ...]}
```

## 3. 按病例推理

`POST /api/predict_case`　body: `{"case": "case1_high_malignant"}`

```json
{"patient_id": "NLST-105742", "p_cal": 0.9406, "lo": 0.8689, "hi": 1.0,
 "tier": "high", "interval_months": 3, "reason": "模型风险值 0.94（区间 0.87–1.00），处于高危，建议 3 个月后复查。",
 "p_views": [0.798, 0.965, ...共 18 个], "model": "lung.onnx", "demo": false}
```

`p_cal` 是校准后概率，`lo/hi` 是置信区间。`tier` 取 `high|mid|low|recheck_by_radiologist`，
最后一档表示"拒识，建议人工复核"。

## 4. 上传两张图推理

`POST /api/predict`　`multipart/form-data`：`file_t0`、`file_t1`（PNG/JPG）、`patient_id`（可选）

返回结构同上。图像会被重采样到 64×64，因此**只适合演示链路，不适合真实阅片**。

## 5. 生成报告草稿

`POST /api/report`　body: `{"patient_id": "NLST-105742"}`

```json
{"version": 2, "source": "template", "report_text": "【影像所见】...\n【印象】...\n【建议】..."}
```

每次生成 version 自增，历史版本留在库里可追溯。`source=pangu` 表示真调了大模型。

## 6. 分层统计

`GET /api/stats`

```json
{"total": 2, "tiers": {"high": 2, "mid": 0, "low": 0, "recheck_by_radiologist": 0},
 "avg_p_cal": 0.9406}
```

统计口径是**已落库的随访记录**，不是演示病例数——刚部署时只有你点过的那些。

## 7. 纵向随访（VDT）

`GET /api/nodule/{case_id}`

```json
{"summary": {"vdt_days": 209.0, "rate_mm_year": 6.32, "state": "growing",
             "state_cn": "生长中", "next_exam": "2026-12-20", "overdue_days": 0,
             "d0": 12.0, "d1": 20.0, "days": 462},
 "records": [{"exam_date": "2025-06-15", "diameter_mm": 12.0, "reader": "演示"},
             {"exam_date": "2026-09-20", "diameter_mm": 20.0, "delta_mm": 8.0, "reader": "演示"}],
 "narrative": "两次检查间隔 462 天，直径 12.0→20.0 mm，体积倍增时间约 209 天（可疑生长）。"}
```

`state` 六态：`new | growing | indeterminate | stable | shrinking | lost`。
`indeterminate`（生长待定）指 VDT 落在 400~600 天灰区——既不能报稳定也不能报生长。

## 8. 补录径线

`POST /api/nodule/{case_id}/followups`

```json
{"exam_date": "2026-12-14", "diameter_mm": 21.5, "reader": "张医生"}
```

返回更新后的 summary。`diameter_mm` 限 1~120，日期需 `YYYY-MM-DD`。
同一天多人读数会被合并（取均值并记录读者名单）。

## 9. 导出 CSV

`GET /api/nodules/export.csv?kind=summary|records`

- `summary`（默认）：一行一个结节，13 列，含 VDT / 状态 / 计划复查日 / 逾期天数
- `records`：逐次径线，含「较上次 mm」列

响应带 **UTF-8 BOM**，Excel 直接双击不乱码。

## 10. 审计日志

`GET /api/audit?limit=50&action=&patient=`

`action` 按动作精确筛选；`patient` 对 `subject`/`detail` 做模糊匹配（用于“这个病人做过什么”的追查）。
返回体额外带 `actions`（当前库里出现过的动作清单），前端下拉即由它填充。

```json
{"items": [{"ts": "2026-12-14T08:17:38+00:00", "actor": "演示医生",
            "action": "predict", "subject": "NLST-105742",
            "detail": "p_cal=0.941 tier=high 病例=case1_high_malignant"}],
 "actions": ["predict", "report", "followup", "export_csv", "login"]}
```

`action` 目前有：`predict` / `report` / `followup` / `export_csv` / `login` / `login_failed` / `import` / `import_case`。
审计是**旁路**：写库失败不会影响医生拿到结论。

## 11. 登录与身份

`POST /api/login` → `{"token": "...", "role": "doctor", "expires_in": 28800}`
`GET /api/me` → `{"username": "doctor", "role": "doctor", "auth_enabled": true}`

## 12. 影像切片（给前端做 T0/T1 对照）

`GET /api/case/{case}/slice?t=0&z=8&scale=4` → PNG

`t` 取 0/1（T0/T1），`z` 取 0~15，`scale` 为整数放大倍数（最近邻，不做插值）。

## 13. 队列看板

`GET /api/cohort` → 全部病例（含导入的纯径线患者）一屏汇总：

```json
{"items":[{"case":"case1_high_malignant","patient_id":"NLST-105742",
           "p_cal":0.9406,"tier":"high","state_cn":"生长中","vdt_days":209.0,
           "next_exam":"2026-12-20","overdue_days":0,"n_records":2}],
 "counts":{"total":5,"overdue":1,"high":1,"growing":1,"indeterminate":1,
           "stable":2,"shrinking":0,"lost":1,"new":0},
 "generated_at":"2026-12-14T09:00:00+00:00"}
```

排序规则：**逾期天数降序 → 风险降序**，逾期病例排最前。

## 14. 批量导入随访径线（CSV）

`POST /api/cohort/import`（multipart，字段 `file`）→
`{"imported": 3, "patients": 2, "errors": [{"line": 5, "reason": "..."}]}`

CSV 表头：`patient_id, exam_date, diameter_mm, reader`（`reader` 可空，默认「导入」）。

- `patient_id` 可以是 `NLST-105742` 或 `105742`（映射到已有演示病例）；
- 新编号会自动建一个「只测径线、没有影像」的导入病例（`m_<id>`）；
- 每行独立校验：日期、直径（0~200 mm）不合法的行跳过并在 `errors` 原样报回，不会废掉整批；
- 模板下载：`GET /api/cohort/import.csv`。

## 15. 导入 npz 病例

`POST /api/cases/import`（multipart：`file` 为 `.npz`，可选 `patient_id/age/sex/lesion_mm`）→

```json
{"case":"u_test-0001","patient_id":"TEST-0001","p_cal":0.9406,"lo":0.8689,
 "hi":1.0,"tier":"high","interval_months":3,"reason":"...","model":"lung.onnx"}
```

`.npz` 里必须有 `roi` 数组，形状 `(2,16,64,64)`，float32，值域 [0,1]。
导入后会立刻跑模型、写入 `manifest.json`，该病例即可在左侧列表中选择并走完全部流程。

---

## 错误约定

| 状态码 | 含义 |
|---|---|
| 400 | 参数格式不对（如日期写成 `2026/12/14`） |
| 401 | 缺令牌或令牌无效 / 过期 |
| 403 | 角色不足 |
| 404 | 病例不存在 |
| 422 | Pydantic 校验失败（字段缺失或越界） |
| 500 | 模型文件缺失或推理异常，看 `detail` |
