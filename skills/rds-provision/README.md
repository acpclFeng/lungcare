# rds-provision

按指定参数开通（或复用）一台华为云 RDS for MySQL 实例，并把连接串写回 env 文件。

## 概述

本技能把「手动在控制台开数据库」固化为可复现的脚本：参数固定、步骤固定、输出固定。
它按需计费开通 RDS for MySQL，创建默认库 / 账号、绑定内网白名单，生成 SQLAlchemy 连接串并写入
`~/lungcare.env`（不直接改项目 `.env`），从而支撑「应用确实使用了华为云托管服务」的证明。

## 特性

* **固定按需计费**：创建时强制 `charge_mode=postPaid`，不落包年包月。
* **密码不硬编码**：运行时从环境变量或交互输入读取。
* **白名单安全**：拒绝 `0.0.0.0/0` / `::/0` 等全网段，仅放行内网。
* **先查后建幂等**：同名实例复用、库 / 账号 / 白名单存在即跳过，可重复执行。
* **有界轮询**：退避 + 总超时，绝不无限等待。
* **写回连接串**：`mysql+pymysql://{user}:{pwd}@{ip}:3306/{db}?charset=utf8mb4` 写入 env 文件。
* **录屏友好**：每步打印「正在做什么」，最后打印含释放命令的创建摘要。

## 前置与安装

* **Python**：3.8+（已在 3.13 验证）。
* **依赖**：`pip install -r scripts/requirements.txt`（`huaweicloudsdkcore`、`huaweicloudsdkrds`）。
* **凭据**：`HUAWEICLOUD_SDK_AK` / `HUAWEICLOUD_SDK_SK` 环境变量。
* **密码**：`RDS_DB_PASSWORD` 环境变量或运行时输入。

## 本地测试与用法

```bash
# 纯逻辑 + dry-run 测试（离线，不触网）
python -m pytest tests -q

# dry-run 自检
python scripts/provision_rds.py --instance-name rds-6525 --region cn-east-3 \
  --whitelist-cidr 192.168.0.0/24 --dry-run --env-file ~/lungcare.env

# 真实执行
python scripts/provision_rds.py --instance-name rds-6525 --region cn-east-3 \
  --spec rds.mysql.x1.large.2 --storage-gb 40 --db-name lungcare --db-user lungcare \
  --whitelist-cidr 192.168.0.0/24 --env-file ~/lungcare.env
```

## 触发场景

- **场景 1：首次开通**
  - 用户（中文）：「帮我开通一台华为云 RDS for MySQL 替换现在的 sqlite，连接串写到 ~/lungcare.env」
  - 用户（English）：「Provision a Huawei Cloud RDS for MySQL instance and write the DSN to ~/lungcare.env」
  - 预期：触发本技能，先查后建、按需计费、写回连接串并打印含释放命令的摘要。
- **场景 2：复用已有实例**
  - 用户（中文）：「rds-6525 已经在用了，直接复用它别新建」
  - 预期：`find_instance_by_name` 命中后跳过创建，补建库 / 账号 / 白名单。

## 输入与输出

**输入（参数）**：`instance_name`、`region`、`spec`、`storage_gb`、`db_name`、`db_user`、
`whitelist_cidr`、`env_file`，以及运行时凭据 / 密码。

**输出**：
- `status`：成功 / 失败（进程退出码 0 / 非 0）。
- `dsn`：`mysql+pymysql://...` 连接串。
- `env_file`：写入的 env 文件路径（默认 `~/lungcare.env`）。
- `summary`：实例 ID、内网地址、端口、计费方式（按需）、释放命令。

## 限制与已知问题

- 白名单接口在不同 SDK 版本命名可能不同；脚本会能力探测，找不到时打印人工指引而不中断。
- 在线规格可售校验依赖 `ListFlavors`；SDK 不支持时跳过，最终由创建接口兜底。
- 新建实例需要 VPC / 子网 / 安全组 / 可用区参数；复用已有实例则不需要。

## 许可证

本项目许可证见 [LICENSE.txt](LICENSE.txt)。