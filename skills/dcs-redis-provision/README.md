# dcs-redis-provision

在指定 region（默认华东-上海一 cn-east-3）按需开通（或复用）一台最小规格的华为云 DCS Redis 实例，并输出内网连接信息。

## 概述

本技能把「手动在控制台开 Redis」固化为可复现的脚本：参数固定、步骤固定、输出固定。
它先查可售规格接口取当前 region **最小可用单机规格**，按需计费开通 DCS Redis，轮询到 `RUNNING`，
补齐安全组放行 ECS 内网段访问 6379，最后输出内网地址、端口与 `redis://` 连接串（密码遮罩）。

## 特性

* **容量不写死**：调用 `ListFlavors` 取当前 region 最小可用单机规格与可用区库存。
* **固定按需计费**：创建时强制 `bss_param.charging_mode=postPaid`，不落包年包月。
* **密码不落盘**：运行时输入，连接串/日志/文件一律遮罩或占位，不出现明文。
* **安全组安全**：拒绝 `0.0.0.0/0` / `::/0` 等全网段，仅放行内网段。
* **先查后建幂等**：同名实例复用、安全组规则存在即跳过，可重复执行。
* **有界轮询**：退避 + 总超时，绝不无限等待。
* **录屏友好**：每步打印「正在做什么」，最后打印含释放命令的创建摘要。

## 前置与安装

* **Python**：3.8+（已在 3.13 验证）。
* **依赖**：`pip install -r scripts/requirements.txt`（`huaweicloudsdkcore`、`huaweicloudsdkdcs`）。
* **可选**：`huaweicloudsdkvpc`（安装后可自动补安全组规则；未安装时脚本打印手工指引，不中断）。
* **凭据**：`HUAWEICLOUD_SDK_AK` / `HUAWEICLOUD_SDK_SK` 环境变量。
* **密码**：`DCS_REDIS_PASSWORD` 环境变量或运行时输入。

## 本地测试与用法

```bash
# 纯逻辑 + dry-run 测试（离线，不触网）
python -m pytest tests -q

# dry-run 自检
python scripts/provision_dcs.py --dry-run --env-file ~/lungcare.env

# 真实执行（同名实例已存在则自动复用）
python scripts/provision_dcs.py --instance-name lungcare-redis --region cn-east-3 \
  --vpc-id <vpc_id> --subnet-id <subnet_id> --security-group-id <sg_id> \
  --client-cidr 192.168.0.0/24 --env-file ~/lungcare.env
```

## 触发场景

- **场景 1：首次开通**
  - 用户（中文）：「帮我在华东-上海一按需开一台最小规格的华为云 DCS Redis，内网连接信息给我」
  - 用户（English）：「Provision a minimal Huawei Cloud DCS Redis instance in cn-east-3 and give me the private endpoint」
  - 预期：先查最小可售单机规格、先查后建、按需创建、轮询 RUNNING、补安全组、输出内网连接信息与含释放命令摘要。
- **场景 2：复用已有实例**
  - 用户（中文）：「lungcare-redis 已经开了，直接复用别新建」
  - 预期：`find_instance_by_name` 命中后跳过创建，仅输出连接信息并补安全组。

## 输入与输出

**输入（参数）**：`instance_name`、`region`、`engine`、`engine_version`、`instance_type`、`capacity`（可选）、
`vpc_id`、`subnet_id`、`security_group_id`、`client_cidr`、`port`、`env_file`，以及运行时凭据 / 密码。

**输出**：
- `status`：成功 / 失败（进程退出码 0 / 非 0）。
- `redis_url`：`redis://:<password>@<private_ip>:6379/0`（显示时密码遮罩）。
- `env_file`：写入的非敏感配置路径（默认 `~/lungcare.env`，不含明文密码）。
- `summary`：实例 ID、内网地址、端口、计费方式（按需）、释放命令与控制台路径。

## 限制与已知问题

- 安全组自动放行依赖 `huaweicloudsdkvpc`；未安装或接口版本差异时打印人工指引而不中断主流程。
- 可售规格与容量以 `ListFlavors` 实时返回为准；不同 region 的 spec_code / 最小容量可能不同。
- 新建实例需要 VPC / 子网 / 安全组参数；复用已有实例则不需要。
- 真实执行需可访问华为云 IAM / DCS 端点（`.build()` 会联网鉴权）。

## 许可证

本项目许可证见 [LICENSE.txt](LICENSE.txt)。