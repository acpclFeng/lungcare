---
name: rds-provision
description: 按指定参数开通（或复用）一台华为云 RDS for MySQL 实例，并把连接串写回 env 文件。固定「按需计费」、密码运行时输入、白名单禁止全网段、先查后建幂等。当用户需要：开通/创建华为云 RDS MySQL 实例、为应用准备托管 MySQL 数据库、生成并写回 DATABASE_URL 连接串到 .env / lungcare.env、或在演示/答辩中证明使用了华为云托管数据库时，使用本技能。触发关键词：华为云 RDS、RDS for MySQL、开通数据库、创建数据库实例、provision RDS、数据库连接串、DATABASE_URL、按需计费 RDS。
metadata:
  id: 70f2b142-2d5a-4a12-9086-28878149bba4
  version: 1.0.0
---

# RDS Provision（华为云 RDS for MySQL 一键开通）

## 用途

按固定参数开通（或复用）一台华为云 RDS for MySQL 实例，创建默认库 / 账号、绑定白名单，
最后生成连接串写入 env 文件（默认 `~/lungcare.env`，**不直接改项目 .env**）。
用于把「演示用 sqlite」切换为「华为云托管 MySQL」，并保证：参数固定、步骤固定、输出固定、可重复执行。

## 硬性约束（务必遵守）

1. 计费方式**固定为按需 `postPaid`**，绝不使用包年包月。
2. 密码**绝不硬编码**：运行时从环境变量 `RDS_DB_PASSWORD` 读取，或交互式 `getpass` 输入。
3. 白名单**禁止** `0.0.0.0/0`、`::/0` 或前缀长度为 0 的全网段，只放行内网段。
4. **先查后建**：同名实例已存在则复用，不新建第二台；库 / 账号 / 白名单存在即跳过（幂等）。
5. 轮询实例状态**有界**：带退避与总超时，绝不无限循环。
6. 每一步都打印「正在做什么」，便于录屏。

## 输入参数

| 参数 | 示例 | 说明 |
|---|---|---|
| `--instance-name` | `rds-6525` | 实例名（必填） |
| `--region` | `cn-east-3` | 华东-上海一（必填） |
| `--spec` | `rds.mysql.x1.large.2` | 2U4G 独享型（默认，`n1` 系列已下线） |
| `--storage-gb` | `40` | 云盘容量，需为 10 的整数倍 |
| `--db-name` | `lungcare` | 默认库名 |
| `--db-user` | `lungcare` | 数据库账号 |
| `--whitelist-cidr` | `192.168.0.0/24` | 仅放行内网段（必填） |
| `--env-file` | `~/lungcare.env` | 连接串输出文件（不覆盖项目 .env） |
| `--db-password` | （不建议） | 仅 dry-run / 测试用；生产请用环境变量 |
| `--dry-run` | | 只校验 + 拼接，不调用云 API（离线自检） |

- 凭据：环境变量 `HUAWEICLOUD_SDK_AK` / `HUAWEICLOUD_SDK_SK`；密码：`RDS_DB_PASSWORD`。
- 新建实例额外需要 `--vpc-id --subnet-id --security-group-id --availability-zone`；**复用已有实例无需提供**。

## 执行流程（脚本自动完成七步）

1. 校验入参（实例名 / 规格格式 / 存储 / 库名 / 账号 / 密码强度 / 白名单）
2. 先查后建：已存在则复用，否则调用 `CreateInstance`（`charge_mode=postPaid`）
3. 轮询实例状态直到 `ACTIVE`（退避 10→20→40→60s 封顶，总超时默认 1200s）
4. 幂等确保：数据库（utf8mb4）/ 账号（并按库授予读写权限）/ 白名单
5. 生成连接串 `mysql+pymysql://{user}:{pwd}@{private_ip}:3306/{db}?charset=utf8mb4`
6. 写入 env 文件（默认 `~/lungcare.env`，仅更新相关键，保留其它配置）
7. 打印创建摘要（实例 ID / 内网地址 / 端口 / 按需计费 / **释放命令**）

## 快速开始

```bash
# 1) 安装依赖（华为云 SDK）
pip install -r scripts/requirements.txt

# 2) 配置凭据与密码（勿写入源码 / 命令行历史）
#    Windows: set / PowerShell: $env:XXX="..." / bash: export XXX=...
export HUAWEICLOUD_SDK_AK=...
export HUAWEICLOUD_SDK_SK=...
export RDS_DB_PASSWORD=...        # 8-32 位，含大写/小写/数字/特殊字符至少 3 类

# 3) 离线自检（不触网）
python scripts/provision_rds.py --instance-name rds-6525 --region cn-east-3 \
  --whitelist-cidr 192.168.0.0/24 --dry-run --env-file ~/lungcare.env

# 4) 真实执行（同名实例已存在则自动复用）
python scripts/provision_rds.py --instance-name rds-6525 --region cn-east-3 \
  --spec rds.mysql.x1.large.2 --storage-gb 40 --db-name lungcare --db-user lungcare \
  --whitelist-cidr 192.168.0.0/24 --env-file ~/lungcare.env
```

## 输出

- 连接串：`mysql+pymysql://{user}:{pwd}@{private_ip}:3306/{db}?charset=utf8mb4`
- env 文件（默认 `~/lungcare.env`）含：`DATABASE_URL`、`RDS_INSTANCE_ID`、`RDS_PRIVATE_IP`、
  `RDS_PORT`、`RDS_BILLING=postPaid` 等；供人工确认后再合并到项目 `.env`。
- 创建摘要：实例 ID、内网地址、端口、按需计费、一条释放命令（如 `hcloud RDS DeleteInstance --instance_id=<id>`）。

## 幂等与重试

- 同名实例存在 → 跳过创建，读取其内网地址复用。
- 库 / 账号已存在 → 跳过；白名单已放行 → 跳过。
- 任一步失败可直接重跑，不会重复建实例 / 建库 / 建账号。

## 连接后验证

```sql
SHOW DATABASES;
SELECT VERSION();
```

## 资源

- `scripts/provision_rds.py`：主入口（CLI 七步流程）
- `scripts/rds_client.py`：华为云 RDS v3 SDK 封装（先查后建 / 轮询 / 库 / 账号 / 白名单）
- `scripts/rds_common.py`：纯逻辑（校验 / DSN / 退避 / env 幂等写入 / 摘要），可离线单测
- `scripts/requirements.txt`：SDK 依赖
- `references/api_reference.md`：参数细则、API 说明、排错、验证 SQL
