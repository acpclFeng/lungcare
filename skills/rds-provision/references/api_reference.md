# rds-provision 参考文档

## 1. 参数校验规则

| 参数 | 规则 |
|---|---|
| instance_name | 4~64 位；字母开头；仅字母/数字/下划线/连字符；不以连字符结尾 |
| region | 形如 `cn-east-3`（`^[a-z]{2}(-[a-z]+)+-\d+$`） |
| spec | 形如 `rds.mysql.x1.large.2`；在线可售性由 `ListFlavors` 二次校验 |
| storage_gb | 40~4000，且为 10 的整数倍 |
| db_name | 1~64 位；字母开头；仅字母/数字/下划线；禁用 mysql / information_schema / performance_schema / sys |
| db_user | 1~32 位；字母开头；仅字母/数字/下划线；禁用 root |
| db_password | 8~32 位；含大写/小写/数字/特殊字符中至少 3 类 |
| whitelist_cidr | 合法 CIDR；禁止 `0.0.0.0/0`、`::/0`、前缀长度 0 |

## 2. 涉及到的华为云 RDS v3 接口

| 步骤 | SDK 方法 | HTTP |
|---|---|---|
| 查询实例（先查后建） | `list_instances`（`ListInstancesRequest(name=...)` 或 `id=...`） | GET /v3/{project_id}/instances |
| 校验可售规格 | `list_flavors`（`ListFlavorsRequest`） | GET /v3/{project_id}/flavors |
| 创建实例 | `create_instance`（`CreateInstanceRequest`） | POST /v3/{project_id}/instances |
| 创建数据库 | `create_database`（`CreateDatabaseRequest`） | POST /v3/{project_id}/instances/{id}/database |
| 查询数据库列表 | `list_databases`（`ListDatabasesRequest`） | GET /v3/{project_id}/instances/{id}/database |
| 创建账号 | `create_db_user`（`CreateDbUserRequest`） | POST /v3/{project_id}/instances/{id}/db_user |
| 查询账号列表 | `list_db_users`（`ListDbUsersRequest`） | GET /v3/{project_id}/instances/{id}/db_user |
| 白名单 | 能力探测 `update_ip_group` 等 | 视 SDK 版本 |

> 说明：不同 `huaweicloudsdkrds` 版本的方法名/请求类可能略有差异；`rds_client.py` 对白名单与规格校验做了能力探测与容错，避免版本差异导致整条流程中断。

## 3. 创建实例关键参数（按需）

```python
CreateInstanceRequestBody(
    name=instance_name,
    datastore=Datastore(type="MySQL", version="8.0"),
    flavor_ref=spec,                       # 如 rds.mysql.x1.large.2
    volume=Volume(type="CLOUDSSD", size=storage_gb),
    region=region,
    availability_zone=az,
    vpc_id=vpc_id, subnet_id=subnet_id, security_group_id=sg_id,
    ha=Ha(mode="single"),
    charge_info=ChargeInfo(charge_mode="postPaid"),   # 硬性约束：按需
    password=password,
)
```

## 4. 轮询策略

- 退避序列：`10, 20, 40, 60, 60, ...`（单次封顶 60s，最多 20 次）。
- 总超时：默认 `--timeout 1200` 秒（约 20 分钟），超时抛 `TimeoutError` 退出。
- 命中 `FAILED / ERROR / FROZEN` 等异常状态立即失败，便于排查。
- 命中 `ACTIVE` 即返回。

## 5. 环境凭据

```bash
# Linux / macOS
export HUAWEICLOUD_SDK_AK=xxxx
export HUAWEICLOUD_SDK_SK=xxxx
export RDS_DB_PASSWORD='Str0ng#Pass'
```
```bat
:: Windows CMD
set HUAWEICLOUD_SDK_AK=xxxx
set HUAWEICLOUD_SDK_SK=xxxx
set RDS_DB_PASSWORD=Str0ng#Pass
```

> 切勿把 AK/SK、密码写入源码、脚本或命令行历史。

## 6. 连接后验证

```bash
mysql -h <private_ip> -P 3306 -u lungcare -p
```
```sql
SHOW DATABASES;
SELECT VERSION();
```

## 7. 失败排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `ModuleNotFoundError: huaweicloudsdkrds` | 未安装 SDK | `pip install -r scripts/requirements.txt` |
| 认证失败 401 | AK/SK 错误或权限不足 | 检查凭据与 IAM 权限（RDS FullAccess） |
| 规格不在可售列表 | 规格在该 region 不可售 / 已下线 | 换用可售规格（如 `x1` 系列） |
| 等待超时 | 创建耗时超预期 | 加大 `--timeout`，或到控制台查看任务进度 |
| 白名单未生效 | SDK 版本无对应接口 | 到控制台「连接管理」手动确认安全组 / 白名单 |

## 8. 释放实例（演示后务必执行）

```bash
hcloud RDS DeleteInstance --cli-region=cn-east-3 --instance_id=<instance_id>
# 或 RDS v3 API：DELETE /v3/{project_id}/instances/{instance_id}
```
