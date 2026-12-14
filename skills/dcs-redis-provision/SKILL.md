---
name: dcs-redis-provision
description: 在指定 region（默认华东-上海一 cn-east-3）按需开通（或复用）一台最小规格的华为云 DCS Redis 实例，并输出内网连接信息。容量不写死——先查可售规格接口取当前 region 最小可用单机规格；固定按需 postPaid、单机、最小规格；密码运行时输入、不落盘、不进日志；安全组禁止 0.0.0.0/0，只放行 ECS 内网段访问 6379；先查后建幂等、有界轮询 RUNNING。当用户需要：开通/创建华为云 DCS Redis 实例、开通分布式缓存 Redis、为应用准备内网 Redis、输出 redis:// 内网连接串、或在演示/答辩中证明使用了华为云托管 Redis 时使用本技能。触发关键词：华为云 DCS、DCS Redis、分布式缓存、开通 Redis、创建 Redis 实例、Redis 内网连接、redis://、按需计费 Redis。
metadata:
  id: 4d8b3c44-14c1-4fcb-b664-ab1fdb2ad1a1
  version: 1.0.0
---

# DCS Redis Provision（华为云 DCS Redis 一键开通）

## 用途

在指定 region（默认华东-上海一 `cn-east-3`，与 ECS 同区域）按需开通（或复用）一台
**最小规格的华为云 DCS Redis 实例**，并输出内网连接信息。固化为可复现脚本：
参数固定、步骤固定、输出固定、可重复执行，每步打印进度便于录屏。

- **容量不写死**：先调用可售规格接口 `ListFlavors`，取当前 region **最小可用单机规格**与可用区库存。
- **计费固定按需**：创建时强制 `bss_param.charging_mode=postPaid`，绝不用包年包月。
- **密码运行时输入**：不硬编码、不落盘、不进日志、不写入任何仓库文件。

## 硬性约束（务必遵守）

1. 计费方式**固定为按需 `postPaid`**，绝不使用包年包月。
2. 密码**绝不硬编码**：运行时从环境变量 `DCS_REDIS_PASSWORD` 读取，或交互式 `getpass` 输入；
   **不写入文件、不打印明文**（连接串/日志/摘要一律遮罩密码）。
3. AK/SK **运行时提供**：从环境变量 `HUAWEICLOUD_SDK_AK` / `HUAWEICLOUD_SDK_SK` 读取，不写入仓库文件。
4. 安全组**禁止** `0.0.0.0/0`、`::/0` 或前缀长度为 0 的全网段访问 6379，只放行 ECS 内网段。
5. **先查后建**：同名实例已存在则复用，不新建第二台；安全组规则存在即跳过（幂等）。
6. 轮询实例状态**有界**：带退避与总超时，绝不无限循环。
7. 每一步都打印「正在做什么」，便于录屏。

## 输入参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--instance-name` | `lungcare-redis` | 实例名 |
| `--region` | `cn-east-3` | 华东-上海一（与 ECS 同区域） |
| `--engine` | `Redis` | 引擎 |
| `--engine-version` | `5.0` | 引擎版本 |
| `--instance-type` | `single` | 单机（single/ha/cluster/proxy） |
| `--capacity` | 自动 | 不写死；默认取当前 region 最小可用单机规格 |
| `--vpc-id` | 无 | 与 ECS 同一 VPC（创建新实例必填） |
| `--subnet-id` | 无 | 与 ECS 同一子网（创建新实例必填） |
| `--security-group-id` | 无 | 安全组（创建新实例必填） |
| `--client-cidr` | `192.168.0.0/24` | 放行访问 6379 的客户端网段（ECS 内网段） |
| `--port` | `6379` | Redis 端口 |
| `--timeout` | `900` | 等待 RUNNING 的总超时秒数 |
| `--env-file` | `~/lungcare.env` | 非敏感连接信息输出文件（不含明文密码） |
| `--password` | 无 | 仅 dry-run/测试用；生产请用环境变量 `DCS_REDIS_PASSWORD` |
| `--dry-run` | 关 | 只校验 + 拼接，不调用云 API（离线自检） |

- 凭据：环境变量 `HUAWEICLOUD_SDK_AK` / `HUAWEICLOUD_SDK_SK`。
- 密码：环境变量 `DCS_REDIS_PASSWORD` 或交互输入（8~64 位，含大写/小写/数字/特殊字符至少 3 类）。

## 执行流程（脚本自动完成七步）

1. 校验入参（实例名 / region / 引擎 / 版本 / 容量 / 类型 / 密码 / 客户端 CIDR）
2. 查可售规格（取最小可用单机规格）+ 先查后建：已存在则复用，否则创建
3. 按需（`postPaid`）创建实例，轮询状态直到 `RUNNING`（退避 10→20→40→60s 封顶，总超时默认 900s）
4. 检查/补齐安全组：放行 `client-cidr` 访问 TCP:6379（已存在则跳过）
5. 生成内网连接信息：`redis://:<password>@<private_ip>:6379/0`（密码遮罩）
6. 写入非敏感配置到 env 文件（仅实例元数据 + 占位连接串，不含密码）
7. 打印创建摘要（实例 ID / 内网地址 / 端口 / 按需计费 / **释放命令与控制台路径**）

## 快速开始

```bash
# 1) 安装依赖（华为云 DCS SDK）
pip install -r scripts/requirements.txt

# 2) 配置凭据与密码（勿写入源码 / 命令行历史）
#    Windows: set  /  PowerShell: $env:XXX="..."  /  bash: export XXX=...
export HUAWEICLOUD_SDK_AK=...
export HUAWEICLOUD_SDK_SK=...
export DCS_REDIS_PASSWORD='Str0ng#Pass1'

# 3) 离线自检（不触网）
python scripts/provision_dcs.py --dry-run --env-file ~/lungcare.env

# 4) 真实执行（同名实例已存在则自动复用）
python scripts/provision_dcs.py --instance-name lungcare-redis --region cn-east-3 \
  --vpc-id <vpc_id> --subnet-id <subnet_id> --security-group-id <sg_id> \
  --client-cidr 192.168.0.0/24 --env-file ~/lungcare.env
```

## 输出

- 连接串：`redis://:<password>@<private_ip>:6379/0`（日志/摘要中密码遮罩为 `******`）。
- env 文件（默认 `~/lungcare.env`）含：`DCS_INSTANCE_ID`、`DCS_PRIVATE_IP`、`DCS_PORT`、
  `DCS_BILLING=postPaid`、`DCS_CAPACITY_GB`、`DCS_SPEC_CODE`、`DCS_REDIS_URL_TEMPLATE`（占位，不含密码）。
- 创建摘要：实例 ID、内网地址、端口、按需计费、一条释放命令 + 控制台释放路径。

## 幂等与重试

- 同名实例存在 → 跳过创建与轮询，读取其内网地址复用。
- 安全组放行规则已存在 → 跳过创建规则。
- 任一步失败可直接重跑，不会重复建实例 / 重复加规则。

## 连接后验证

```bash
redis-cli -h <private_ip> -p 6379 -a '<password>' PING   # 期望返回 PONG
```

## 资源

- `scripts/provision_dcs.py`：主入口（CLI 七步流程）
- `scripts/dcs_client.py`：华为云 DCS v2 SDK 封装（先查后建 / 可售规格 / 轮询 / 安全组）
- `scripts/dcs_common.py`：纯逻辑（校验 / 规格选择 / 连接串 / 退避 / env 幂等写入 / 摘要），可离线单测
- `scripts/requirements.txt`：SDK 依赖
- `references/api_reference.md`：参数细则、API 说明、排错、验证命令、释放方式
