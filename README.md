# 肺影随访 · 面向基层的肺结节纵向随访智能决策助手

> 第十一届华为 ICT 大赛中国创新赛 · 赛题 1「基于华为云产品打造 AI 创新应用」
> 杭州电子科技大学 · EWBOOM 队
>
> 开源地址：<https://github.com/acpclFeng/lungcare> · MIT License · 在线 Demo：<http://115.175.72.194:8098/>

## 它解决什么

低剂量 CT 筛查普及后，「肺结节」从一个诊断结论变成一种需要长期管理的状态。基层真正缺的不是
「这次是不是癌」，而是**「这个病人下一次什么时候回来」**。

现有 AI 辅助诊断产品几乎都停在「单次影像 + 良恶性概率」：给一个数字便结束，既不回答
「3 个月还是 12 个月复查」，也解释不了「为什么」；概率普遍未校准，医生不敢采信。

本项目把问题重新定义为**纵向随访的节奏决策**：输入同一患者 T0 / T1 两次 LDCT 的结节区域，
输出**校准后的风险分层、置信区间与随访建议**（3 / 6 / 12 个月），并强制加一条**拒识规则**——
两个时点意见跨档、或区间跨过高危阈值时，系统明确给出「建议人工复核」，而不是硬凑一个概率。

## 效果（NLST 公开队列，患者级 5 折交叉验证）

| 指标 | 数值 | 说明 |
|---|---|---|
| AUC（部署口径） | **0.917 ± 0.033** | 18 视图 TTA，5 折 OOF |
| AUC（3 种子平均） | 0.920 ± 0.034 | 与论文 / 基线对比用 |
| 文献协议基线 | 0.724 ± 0.036 | 按原协议复现 |
| 团队手工几何特征基线 | 0.855 | 本方案相对提升 **+0.065** |
| 期望校准误差 ECE | **0.0587 → 0.0412** | 温度缩放后，AUC 不变 |
| 单例 CPU 延迟 | **0.44 s** | 含 18 视图预处理，无 GPU |
| 拒识率 | **12.3%** | 被拒的 48 例中 71% 为恶性 |

> 数据：NLST 公开纵向队列 390 例（160 恶性 / 230 良性），1277 个 ROI，两次检查间隔中位 364 天。

## 系统怎么跑

```
浏览器（上传 / 看结论 / 取报告）
      │  HTTPS + JSON
      ▼
ECS · FastAPI 推理服务 ── 18 视图 TTA 前向 ──► 校准概率 + 区间
      │                                          │
      │                                          ▼
      │                                    三档分流 / 拒识
      ├─► RDS for MySQL   随访档案、报告版本、审计日志（已接入）
      ├─► Redis (DCS)     推理/报告缓存（REDIS_URL，未配置则透明退化直算）
      └─► OBS             原始 ROI、报告 PDF（预留接入点，当前存本地磁盘）
                     │
                     ▼
            盘古大模型（MaaS）→ 三段式报告草稿（预留接入点，未配置时降级模板）
```

![云上技术架构](docs/architecture.png)

## 纵向随访与生长判读（VDT）

一次概率只能回答「这次像不像癌」；决定下一次什么时候复查的是**生长速度**。
医生录入每次的结节径线，系统按球体体积换算给出 VDT（体积倍增时间）、年增长速率、
六态状态机（新发现 / 生长中 / 生长待定 / 稳定 / 缩小 / 失访）与下一次复查日期。

```
VDT = (ln2 / 3) · Δt / ln(d1 / d0)        d0、d1 为前后两次最长径，Δt 为间隔天数
```

| VDT | 判读 | 依据 |
|---|---|---|
| < 400 天 | 可疑生长 | 文献常用切点 |
| 400 ~ 600 天 | 生长待定 | 灰区，既不能报稳定也不能报生长 |
| > 600 天 | 稳定 | 同上 |

计划复查日由模型给出的 3 / 6 / 12 个月推出；超过计划日 90 天未复查标为「失访」，
但**生长中的病例不因逾期而降级**——风险优先级高于流程状态。

> **一个必须交代的取舍**：径线**不取**图像估计值。我们试过用 ROI 阈值分割反推等效直径，
> 在演示病例上偏差可达 2 倍（20 mm 的结节估成 13 mm，30 mm 的估成 72 mm），因为 64×64 的 ROI
> 已经丢掉了边缘细节。所以 VDT 只吃医生录入的径线，把「测不准」留给真正的测量工具（PACS 卡尺），
> 系统只负责算它算不动的那部分。

配套两条落地能力：**一键导出 CSV**（汇总 / 逐次径线两种口径，带 BOM，Excel 直接打开不乱码）
和**全操作审计**（谁、何时、对哪个病例做了什么）——后者是「模型给建议、医生签字」
这条责任链能被医院信息科接受的前提。

**18 视图怎么来的**：以结节中心沿 z 轴取 16 层 ROI，每个时点取 z±1 三层 × 3 种视场
（64 / 48 / 32 mm）× 2 个时点 = 18 个视图。全部预处理（裁剪、缩放、归一化、堆叠）
都编译进了 ONNX 计算图，服务端只喂 `(B, 2, 16, 64, 64)` 的原始 ROI。

## 快速开始（本地）

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 有导出好的模型时
INFER_BACKEND=onnx uvicorn api.main:app --port 8098

# 没有模型也能跑通整条链路（确定性伪概率）
INFER_BACKEND=stub uvicorn api.main:app --port 8098
```

打开 <http://127.0.0.1:8098/> 即可。顶部那行会显示当前是 `onnx` 还是 `stub`、报告走的是
`template` 还是 `pangu`——演示时可以直接指着这一行说明「现在跑的是真模型」。

## 部署到华为云 ECS（一键）

在仓库根目录执行：

```bash
sudo bash deploy/install.sh
```

它会：检查 Python 版本（numpy 2.5 需要 ≥ 3.11，Ubuntu 22.04 自带的 3.10 不够，脚本会自动处理）→
建用户与 venv → 装依赖 → 生成 `.env` → 注册 systemd（开机自启、崩溃重启）→ 健康检查。

服务常驻管理：

```bash
journalctl -u lungcare -f              # 看日志
sudo systemctl restart lungcare        # 改完 .env 后重启
```

也可以用 Docker：

```bash
docker build -t lungcare .
docker run -d --name lungcare -p 8098:8098 --env-file .env lungcare
```

### 在本机改完代码后，同步到服务器

Windows 本机（仓库根目录）：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\sync.ps1
```

它会 scp 代码/病例数据并 `systemctl restart lungcare`，最后 curl `/api/healthz` 自检。
Linux/macOS 直接用 `scp -r` 或先 `git push` 再在服务器 `git pull`。

### CodeArts Skill：one-click-deploy（带分步计时）

仓库内置一个项目级 Skill：`.codeartsdoer/skills/one-click-deploy/SKILL.md`（CodeArts IDE 打开本项目自动发现）。
在 CodeArts 对话里说「用 one-click-deploy 技能把肺影随访部署到 ECS」，智能体会执行：

```powershell
powershell -ExecutionPolicy Bypass -File deploy\deploy_with_timing.ps1 -Server 115.175.72.194
```

脚本按 代码同步 / 病例同步 / 文档同步 / 重启服务 / 健康检查 五步执行并分别计时，
写出 `deploy/timings.json`（同时上传到服务器 `/opt/lungcare/deploy/timings.json`）。
实测本机 → ECS 一次全量部署约 **16 秒**（见 `deploy/timings.json`）。

### CodeArts Skill：rds-provision（开通 / 复用 RDS，写回连接串）

由 CodeArts 代码智能体用 skill-creator 生成，留存于 `skills/rds-provision/`（本地生效路径 `.codeartsdoer/skills/rds-provision/`）。
固定规则：按需 `postPaid`、白名单仅放行内网段（禁止 `0.0.0.0/0`）、同名实例先查后建幂等、
库 / 账号（按库授权读写）/ 白名单存在即跳过、密码运行时输入不硬编码、连接串写入独立的 `lungcare.env` 不直接改项目 `.env`。
2026-12-14 在 `cn-east-3` 复用 `rds-6525` 实测跑通（创建账号 `lungcare`、补授权、ECS 连接验证 `SHOW DATABASES` / `SELECT VERSION() = 8.4.7`）。
详见 `skills/rds-provision/README.md`。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `INFER_BACKEND` | `onnx` | `onnx` 走真模型；`stub` 用确定性伪概率演示 |
| `DATABASE_URL` | 空（sqlite `data/app.db`） | 填 `mysql://user:pass@host:3306/db` 即切到华为云 RDS |
| `LLM_PROVIDER` | `none` | `none` 用模板；`pangu` / `openai` 调 OpenAI 兼容接口 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | 空 | 盘古（ModelArts Studio）的接入点与密钥 |
| `REDIS_URL` | 空 | `redis://:密码@192.168.0.28:6379/0`；留空则不用缓存（功能不受影响） |
| `OBS_BUCKET` / `OBS_ENDPOINT` / `OBS_AK` / `OBS_SK` | 空 | 留空则写本地磁盘 |

完整样例见 [`.env.example`](.env.example)。

## 鉴权（RBAC + JWT）

默认**关闭**，因为竞赛演示要一键打开页面。设 `AUTH_ENABLED=1` 后：

```bash
export AUTH_ENABLED=1
export JWT_SECRET=换成你自己的随机串       # 不设就用开发默认值，千万别上生产

curl -s -X POST localhost:8098/api/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"doctor","password":"demo1234"}'
# → {"token":"eyJ...","role":"doctor", ...}

curl -s -X POST localhost:8098/api/predict_case \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"case":"case1_high_malignant"}'
```

规则很简单：**读接口开放，写接口要票**。`/api/healthz`、`/api/cases`、`/api/case/{c}/slice`
不拦（不然页面都打不开），`predict / predict_case / report / followups / export / audit`
要 `doctor` 及以上。密码用 PBKDF2-HMAC-SHA256（20 万轮）存，JWT 是 HS256、8 小时有效。

两个演示账号：`doctor / demo1234`、`admin / admin1234`。首次登录时自动建表并播种。

## 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/healthz` | 健康检查，返回模型、报告来源与缓存描述 |
| GET | `/api/cases` | 5 个演示病例（覆盖五种结局） |
| POST | `/api/predict_case` | 按病例名推理，返回 `p_cal / lo / hi / tier / interval_months` |
| POST | `/api/predict` | 上传 T0 / T1 两张图推理 |
| POST | `/api/report` | 生成三段式报告草稿并落库（版本自增） |
| GET | `/api/followup/{patient_id}` | 该患者历次随访记录 |
| GET | `/api/stats` | 各分层例数、平均风险值 |
| GET | `/api/nodule/{case_id}` | 纵向随访视图：逐次径线、VDT、状态、计划复查日、判读说明 |
| POST | `/api/nodule/{case_id}/followups` | 补录一次径线测量（`exam_date` / `diameter_mm` / `reader`） |
| GET | `/api/nodules/export.csv` | `kind=summary`（默认）汇总表；`kind=records` 逐次径线表 |
| GET | `/api/audit` | 审计日志（`limit` 默认 50；`action` 按动作筛、`patient` 模糊筛；返回体带 `actions` 清单），旁路写库，失败不影响主流程 |
| GET | `/api/cohort` | 队列看板：全队列的六态、VDT、计划复查日、逾期天数与分类计数 |
| POST | `/api/cohort/import` | CSV 批量导入外部队列（`data` 字段，逐行校验，坏行单列返回） |
| GET | `/api/cohort/template` | CSV 导入口径模板（带 BOM，Excel 可直接打开） |
| POST | `/api/cases/import` | 上传 `.npz` 病例（`overwrite=true` 可覆盖同名导入病例） |
| DELETE | `/api/cases/{case}` | 删除已导入病例（内置演示病例不可删） |
| GET | `/api/case/{case_id}/slice` | 某时点某一层 ROI 切片 PNG（前端 T0/T1 对照） |
| POST | `/api/login` | 登录换 JWT（`AUTH_ENABLED=1` 时启用） |
| GET | `/api/me` | 当前身份与角色 |

## 目录结构

```
api/decide.py         决策层：阈值、三档分流、拒识、措辞（纯标准库，零依赖）
api/clinical.py       随访层：VDT、六态状态机、复查计划、判读措辞（纯标准库）
api/infer.py          模型层：torch 加载 ckpt、视图展开、温度校准（离线科研用，容器里不装）
api/llm.py            盘古适配层：OpenAI 兼容协议 + 数字审计防编造 + 自动降级
api/main.py           FastAPI 服务层（CodeArts 生成，含 RDS 双驱动适配）
web/index.html        可交互 Demo 页面
model/export_onnx.py  ckpt → ONNX（端到端，含预处理）+ 数值一致性校验
model/lung.onnx       导出产物
deploy/install.sh     ECS 一键部署
deploy/lungcare.service  systemd 单元
data/cases/           5 个演示病例（npz + manifest）
tools/                病例挑选、指标复算等脚本
tests/                74 项自动化测试（决策层 / 随访层 / HTTP 接口 / CSV / 审计 / 鉴权）
```

### 三层分离是刻意的

- **决策层**（`decide.py`）纯标准库，因为它承载临床规则，必须能被审查、被单独测试；
- **模型层**（`infer.py`）依赖 torch，只在科研机上跑，容器里不装——服务端只需要 ONNX；
- **服务层**（`main.py`）绝不 `import infer`，只认 `decide` 和 `onnxruntime`。

这样一来，"阈值从哪来""模型算的是什么""服务怎么拼起来"三件事可以分开答辩，也分开复现。

## 与华为云的关系

| 华为云能力 | 用在哪 | 状态 |
|---|---|---|
| 码道 CodeArts 代码智能体 | 生成服务层骨架、Dockerfile、修 ONNX 维度/PDF 排版/跨域三类故障 | 已使用 |
| ECS | 用户态服务部署 | 见 `deploy/` |
| RDS for MySQL | 随访档案与报告版本 | 代码支持，填 `DATABASE_URL` 即切换 |
| Redis (DCS) | 推理/报告缓存 | 已接入（REDIS_URL，失败自动降级） |
| OBS | 影像与报告制品 | 待接入（占位） |
| 盘古大模型（MaaS） | 报告草稿生成 | 代码支持，填 `LLM_*` 即启用；未配置时自动降级模板 |

## 复现

```bash
python tools/pick_cases.py        # 重新挑 5 个演示病例（会打印每例的 p / 区间 / 分层）
python tools/repick_case3.py      # 按 ROI 质量重挑中间地带那个病例
python -m pytest -q               # 74 项单测，约 2 秒
```

投稿前自检（字数上限 / 占位符 / 关键文件 / git 状态 / 线上健康）：

```bash
python tools/preflight.py --url http://<你的 ECS 公网 IP>:8098
```

## 免责声明

本项目为竞赛作品与研究原型，输出仅供临床参考，**不构成诊断结论**，最终诊断以医师意见为准。

## 许可

MIT，见 [LICENSE](LICENSE)。转载与二次开发请保留免责声明。
