# dcs-redis-provision 参考文档

## 1. 参数校验规则

| 参数 | 规则 |
|---|---|
| instance_name | 4~64 位；字母开头；仅字母/数字/下划线/连字符；不以连字符结尾 |
| region | 形如 `cn-east-3`（`^[a-z]{2}(-[a-z]+)+-\d+$`） |
| engine | 仅 `Redis` / `Memcached`（默认 Redis） |
| engine_version | 形如 `5.0` / `6.0` / `4.0` |
| capacity_gb | >0 且 <=1024；允许小数（如 0.125）；真正可售性由 `ListFlavors` 决定 |
| instance_type | single / ha / cluster / proxy（`master_standby` 视同 ha；默认 single） |
| password | 8~64 位；含大写/小写/数字/特殊字符中至少 3 类 |
| client_cidr | 合法 CIDR；禁止 `0.0.0.0/0`、`::/0`、前缀长度 0 |

## 2. 涉及到的华为云 DCS v2 接口

| 步骤 | SDK 方法 | HTTP |
|---|---|---|
| 查询实例（先查后建） | `list_instances(ListInstancesRequest(name=..., name_equal=True))` | GET /v2/{project_id}/instances |
| 查询可售规格 | `list_flavors(ListFlavorsRequest(engine, engine_version, cache_mode))` | GET /v2/{project_id}/flavors |
| 查询可用区 | `list_available_zones(ListAvailableZonesRequest())` | GET /v2/{project_id}/available-zones |
| 创建实例 | `create_instance(CreateInstanceRequest(body=CreateInstanceBody(...)))` | POST /v2/{project_id}/instances |
| 查询实例详情/状态 | `show_instance(ShowInstanceRequest(instance_id=...))` | GET /v2/{project_id}/instances/{id} |
| 删除实例 | `delete_single_instance(DeleteSingleInstanceRequest(instance_id=...))` | DELETE /v2/{project_id}/instances/{id} |

> 说明：不同 `huaweicloudsdkdcs` 版本字段命名可能略有差异；`dcs_client.py` 用 `_field()` 做多字段名兼容，
> 安全组能力做探测与容错，避免版本差异导致整条流程中断。

## 3. 规格选择（不写死容量）

1. 调 `list_flavors(engine="Redis", engine_version="5.0", cache_mode="single")`。
2. 过滤 `cache_mode == instance_type`；过滤 `az_codes` 为空（无库存）的规格。
3. 若指定 `--capacity` 且该容量有可售，则优先精确匹配。
4. 否则按 `capacity` 升序取**最小**规格；取其 `spec_code` 与 `az_codes` 用于创建。
5. 若无可售规格，报错并提示调整 `--instance-type` / `--engine-version`。

> `spec_code` 与最小容量因 region 而异（示例仅示意，实际以 `ListFlavors` 返回为准）。

## 4. 创建实例关键参数（按需 / 单机）

```python
CreateInstanceBody(
    name=instance_name,
    engine="Redis",
    engine_version="5.0",
    capacity=0.125,                 # 由 ListFlavors 选出的最小可用容量
    spec_code="redis.single.xu1.tiny.0.125",  # 由 ListFlavors 选出
    az_codes=["cn-east-3a"],        # 由 ListFlavors 选出的可用区
    vpc_id=vpc_id, subnet_id=subnet_id, security_group_id=sg_id,
    password=password,
    port=6379,
    no_password_access=False,
    bss_param=BssParam(charging_mode="postPaid"),   # 硬性约束：按需
)
```

- DCS 的「单机/主备」由 `spec_code`（及 `cache_mode`）体现；单机通过 `cache_mode=single` 的规格保证。
- 计费走 `bss_param.charging_mode=postPaid`；**不要**设置 `period_type` / `period_num`。

## 5. 轮询策略

- 退避序列：`10, 20, 40, 60, 60, ...`（单次封顶 60s，最多 40 次）。
- 总超时：默认 `--timeout 900` 秒，超时抛 `TimeoutError` 退出。
- 命中 `CREATEFAILED / ERROR / FROZEN / DELETED` 等异常状态立即失败，便于排查。
- 命中 `RUNNING` 即返回。

## 6. 安全组

- 目标：允许 `client_cidr`（默认 `192.168.0.0/24`，ECS 内网段）访问实例的 `TCP:6379`。
- 安装 `huaweicloudsdkvpc` 时脚本自动查重后创建入方向规则（幂等）。
- 未安装时打印控制台路径与 `hcloud` 命令，需人工补齐：
  - 控制台：`VPC > 安全组 > <sg> > 入方向规则 > 添加规则`：协议 TCP、端口 6379、源地址 `192.168.0.0/24`。
- **禁止**放行 `0.0.0.0/0` 访问 6379。

## 7. 环境凭据

```bash
# Linux / macOS
export HUAWEICLOUD_SDK_AK=xxxx
export HUAWEICLOUD_SDK_SK=xxxx
export DCS_REDIS_PASSWORD='Str0ng#Pass1'
```
```bat
:: Windows CMD
set HUAWEICLOUD_SDK_AK=xxxx
set HUAWEICLOUD_SDK_SK=xxxx
set DCS_REDIS_PASSWORD=Str0ng#Pass1
```

> 切勿把 AK/SK、密码写入源码、脚本、env 文件或命令行历史。

## 8. 连接后验证

```bash
redis-cli -h <private_ip> -p 6379 -a '<password>' PING   # 期望返回 PONG
```

## 9. 失败排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `ModuleNotFoundError: huaweicloudsdkdcs` | 未安装 SDK | `pip install -r scripts/requirements.txt` |
| `ConnectionException ... iam` | 无法访问 IAM 端点 | 检查网络 / 代理，确认能访问华为云 |
| 认证失败 401 | AK/SK 错误或权限不足 | 检查凭据与 IAM 权限（DCS FullAccess） |
| 无可售规格 | 该 region 无对应规格库存 | 调整 `--instance-type` / `--engine-version` 或换可用区 |
| 等待超时 | 创建耗时超预期 | 加大 `--timeout`，或到控制台查看任务进度 |
| 安全组未放行 | 未装 VPC SDK / 版本差异 | 按第 6 节控制台手工放行 |

## 10. 释放实例（演示后务必执行）

```bash
hcloud DCS DeleteSingleInstance --cli-region=cn-east-3 --instance_id=<instance_id>
# 或 DCS v2 API：DELETE /v2/{project_id}/instances/{instance_id}
# 控制台：分布式缓存服务 DCS > 实例管理 > 选中实例 > 更多 > 删除
```
