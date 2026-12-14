#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dcs-redis-provision 纯逻辑工具（不依赖华为云 SDK，可离线单元测试）。

职责：
- 入参校验（实例名 / region / 引擎 / 版本 / 容量 / 实例类型 / VPC / 子网 / 安全组 / 密码 / 客户端 CIDR）
- 可售规格选择（从 ListFlavors 结果里挑当前 region「最小可用单机规格」）
- Redis 内网连接串拼接（密码做 URL 编码；日志与文件只保留占位，绝不落明文）
- 有界轮询退避序列（封顶，避免死循环）
- env 文件幂等写入（只写非敏感键，连接串用占位模板）
- 创建摘要格式化（密码遮罩 + 含释放命令）
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import quote

# DCS 只允许按需计费（硬性约束：绝不默认包年包月）
CHARGE_MODE_POSTPAID = "postPaid"
DEFAULT_PORT = 6379

# 禁止的放行网段（硬性约束：不允许把 6379 暴露到全网）
FORBIDDEN_CIDRS = {"0.0.0.0/0", "::/0"}

# DCS 缓存模式：single=单机 / ha=主备 / cluster=集群 / proxy=读写分离
VALID_INSTANCE_TYPES = {"single", "ha", "cluster", "proxy", "master_standby"}

# 支持的引擎（本技能聚焦 Redis，保留 Memcached 兼容）
VALID_ENGINES = {"redis": "Redis", "memcached": "Memcached"}


class ValidationError(ValueError):
    """入参校验失败时抛出。"""


def validate_instance_name(name):
    """DCS 实例名：4~64 位，字母开头，仅含字母/数字/下划线/连字符，不能以连字符结尾。"""
    if not isinstance(name, str) or not name:
        raise ValidationError("instance_name 不能为空")
    if not (4 <= len(name) <= 64):
        raise ValidationError("instance_name 长度须为 4~64，当前 %d" % len(name))
    if not re.match(r"^[A-Za-z]", name):
        raise ValidationError("instance_name 必须以字母开头：%s" % name)
    if not re.match(r"^[A-Za-z0-9_-]+$", name):
        raise ValidationError("instance_name 只能含字母/数字/下划线/连字符：%s" % name)
    if name.endswith("-"):
        raise ValidationError("instance_name 不能以连字符结尾：%s" % name)
    return name


def validate_region(region):
    """region 形如 cn-east-3（华东-上海一）。"""
    if not isinstance(region, str) or not region:
        raise ValidationError("region 不能为空")
    if not re.match(r"^[a-z]{2}(-[a-z]+)+-\d+$", region):
        raise ValidationError("region 格式非法（示例 cn-east-3）：%s" % region)
    return region


def validate_engine(engine):
    """引擎名：Redis / Memcached（大小写不敏感），返回官方规范大小写。"""
    if not isinstance(engine, str) or not engine:
        raise ValidationError("engine 不能为空")
    key = engine.strip().lower()
    if key not in VALID_ENGINES:
        raise ValidationError("engine 仅支持 Redis / Memcached，当前 %s" % engine)
    return VALID_ENGINES[key]


def validate_engine_version(version):
    """引擎版本：形如 3.0 / 4.0 / 5.0 / 6.0（由可售规格接口最终校验）。"""
    if not isinstance(version, str) or not version:
        raise ValidationError("engine_version 不能为空")
    if not re.match(r"^\d+(\.\d+){1,2}$", version):
        raise ValidationError("engine_version 格式非法（示例 5.0）：%s" % version)
    return version


def validate_capacity(capacity):
    """容量 GB：>0 且 <=1024；允许 0.125 这类小数（真正可售性由 ListFlavors 决定）。"""
    if capacity is None:
        return None
    try:
        n = float(capacity)
    except (TypeError, ValueError) as exc:
        raise ValidationError("capacity_gb 必须是数字：%r" % (capacity,)) from exc
    if n <= 0:
        raise ValidationError("capacity_gb 必须大于 0，当前 %s" % n)
    if n > 1024:
        raise ValidationError("capacity_gb 不能超过 1024GB，当前 %s" % n)
    return n


def validate_instance_type(instance_type):
    """实例类型（DCS cache_mode）：single 单机 / ha 主备 / cluster 集群 / proxy 读写分离。"""
    if not isinstance(instance_type, str) or not instance_type:
        raise ValidationError("instance_type 不能为空")
    key = instance_type.strip().lower()
    if key not in VALID_INSTANCE_TYPES:
        raise ValidationError(
            "instance_type 仅支持 %s，当前 %s"
            % ("/".join(sorted(VALID_INSTANCE_TYPES)), instance_type)
        )
    return key


def _validate_resource_id(value, label):
    if not isinstance(value, str) or len(value.strip()) < 3:
        raise ValidationError("%s 不能为空（真实创建需提供有效的资源 ID）" % label)
    return value.strip()


def validate_vpc_id(vpc_id):
    return _validate_resource_id(vpc_id, "vpc_id")


def validate_subnet_id(subnet_id):
    return _validate_resource_id(subnet_id, "subnet_id")


def validate_security_group_id(sg_id):
    return _validate_resource_id(sg_id, "security_group_id")


def validate_password(password):
    """Redis 密码：8~64 位，且至少包含大写/小写/数字/特殊字符中的 3 类。"""
    if not isinstance(password, str) or not password:
        raise ValidationError("password 不能为空（必须运行时输入，不允许硬编码）")
    if not (8 <= len(password) <= 64):
        raise ValidationError("password 长度须为 8~64，当前 %d" % len(password))
    classes = 0
    if re.search(r"[A-Z]", password):
        classes += 1
    if re.search(r"[a-z]", password):
        classes += 1
    if re.search(r"\d", password):
        classes += 1
    if re.search(r"[^A-Za-z0-9]", password):
        classes += 1
    if classes < 3:
        raise ValidationError("password 需至少包含大写/小写/数字/特殊字符中的 3 类")
    return password


def validate_client_cidr(cidr):
    """客户端放行网段 CIDR：合法网段，禁止 0.0.0.0/0、::/0 等全放行网段。"""
    if not isinstance(cidr, str) or not cidr.strip():
        raise ValidationError("client_cidr 不能为空")
    cidr = cidr.strip()
    if cidr in FORBIDDEN_CIDRS:
        raise ValidationError("client_cidr 不允许使用 %s（会把 6379 暴露到全网）" % cidr)
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise ValidationError("client_cidr 不是合法 CIDR：%s" % exc) from exc
    if net.prefixlen == 0:
        raise ValidationError("client_cidr 不允许前缀长度为 0 的全网段")
    return str(net)


def _norm_mode(mode):
    """把各种写法归一到 DCS cache_mode：master_standby 视同 ha。"""
    m = str(mode or "").strip().lower()
    return "ha" if m in ("master_standby", "master-standby", "masterstandby") else m


def select_smallest_flavor(flavors, instance_type="single", desired_capacity=None):
    """从可售规格列表中挑选最小可用规格。

    flavors: list[dict]，每项至少含：
        spec_code, capacity, cache_mode, engine, engine_version, az_codes(list)
    返回：选中的 dict（附带命中原因），或 None（无可售规格）。
    """
    itype = _norm_mode(instance_type) or "single"
    candidates = []
    for f in flavors or []:
        if _norm_mode(f.get("cache_mode")) != itype:
            continue
        if not f.get("az_codes"):
            # 没有可用区库存，跳过
            continue
        try:
            cap = float(f.get("capacity"))
        except (TypeError, ValueError):
            continue
        candidates.append((cap, f))
    if not candidates:
        return None

    # 指定容量时优先精确匹配（仍要求可售）
    if desired_capacity is not None:
        try:
            want = float(desired_capacity)
        except (TypeError, ValueError):
            want = None
        if want is not None:
            for cap, f in candidates:
                if abs(cap - want) < 1e-9:
                    return f

    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


def build_redis_url(password, host, port=DEFAULT_PORT, db=0):
    """拼接内网连接串：redis://:<pwd>@<host>:<port>/<db>（密码 URL 编码）。"""
    if not host:
        raise ValidationError("构建连接串失败：host（内网地址）为空")
    return "redis://:%s@%s:%d/%d" % (
        quote(str(password), safe=""),
        host,
        int(port or DEFAULT_PORT),
        int(db),
    )


def render_url_template(host, port=DEFAULT_PORT, db=0):
    """生成不含明文密码的连接串模板，用于写入文件 / 打印。"""
    return "redis://:<password>@%s:%d/%d" % (host, int(port or DEFAULT_PORT), int(db))


def mask_redis_url(url):
    """把连接串中的密码段遮罩成 ******（用于日志 / 摘要，避免明文落日志）。"""
    return re.sub(r"(redis://:)[^@]*(@)", r"\1******\2", url)


def backoff_delays(initial=10, factor=2, max_delay=60, max_attempts=30):
    """生成有界退避等待序列（秒）。长度 = max_attempts，单次封顶 max_delay。"""
    if max_attempts <= 0:
        return []
    delays = []
    current = initial
    for _ in range(max_attempts):
        delays.append(min(current, max_delay))
        current *= factor
    return delays


def render_env_block(info):
    """渲染写入 env 的配置块（只含非敏感键，连接串为占位模板，绝不含明文密码）。"""
    keys = [
        ("DCS_INSTANCE_ID", info.get("instance_id")),
        ("DCS_INSTANCE_NAME", info.get("instance_name")),
        ("DCS_REGION", info.get("region")),
        ("DCS_PRIVATE_IP", info.get("private_ip")),
        ("DCS_PORT", info.get("port")),
        ("DCS_BILLING", info.get("billing")),
        ("DCS_CAPACITY_GB", info.get("capacity_gb")),
        ("DCS_SPEC_CODE", info.get("spec_code")),
        ("DCS_REDIS_URL_TEMPLATE", info.get("url_template")),
    ]
    lines = ["# ==== 由 dcs-redis-provision 技能生成（不含密码，请运行时自行注入）===="]
    for k, v in keys:
        if v is not None:
            lines.append("%s=%s" % (k, v))
    return "\n".join(lines) + "\n"


def upsert_env_file(path, kv_pairs, header="# ==== managed by dcs-redis-provision ===="):
    """幂等写入 env 文件：仅更新/追加给定 key，保留文件中的其它配置。返回绝对路径。"""
    p = Path(path).expanduser()
    kv_pairs = dict(kv_pairs)
    existing_lines = []
    if p.exists():
        existing_lines = p.read_text(encoding="utf-8").splitlines()

    seen = set()
    out = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            out.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in kv_pairs:
            out.append("%s=%s" % (key, kv_pairs[key]))
            seen.add(key)
        else:
            out.append(line)

    missing = [(k, v) for k, v in kv_pairs.items() if k not in seen]
    if missing:
        if header not in out:
            if out and out[-1].strip() != "":
                out.append("")
            out.append(header)
        for k, v in missing:
            out.append("%s=%s" % (k, v))

    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return str(p)


def build_release_hint(instance_id, region, instance_name):
    """生成一条释放命令 / 控制台路径提示（防止忘记删除实例持续计费）。"""
    return (
        "hcloud DCS DeleteSingleInstance --cli-region=%s --instance_id=%s\n"
        "# 等价 DCS v2 API：DELETE /v2/{project_id}/instances/%s （实例名 %s）\n"
        "# 控制台路径：分布式缓存服务 DCS > 实例管理 > 选中实例 %s > 更多 > 删除"
        % (region, instance_id, instance_id, instance_name, instance_name)
    )


def format_summary(info):
    """格式化「创建摘要」，方便录屏核对（密码一律遮罩，不出现明文）。"""
    release_cmd = info.get("release_cmd") or build_release_hint(
        info.get("instance_id"), info.get("region"), info.get("instance_name")
    )
    ip = info.get("private_ip")
    port = info.get("port")
    verify = self_verify_cmd(ip, port)
    lines = [
        "==================== DCS Redis 创建摘要 ====================",
        "实例名称   : %s" % info.get("instance_name"),
        "实例 ID    : %s" % info.get("instance_id"),
        "内网地址   : %s" % ip,
        "端口       : %s" % port,
        "计费方式   : %s（按需）" % info.get("billing"),
        "实例类型   : %s" % info.get("instance_type"),
        "规格       : %s" % info.get("spec_code"),
        "容量       : %s GB" % info.get("capacity_gb"),
        "连接串     : %s" % mask_redis_url(info.get("redis_url") or render_url_template(ip, port)),
        "密码提示   : 请使用你运行时输入的密码，切勿写入任何文件或日志",
        "验证命令   : %s" % verify,
        "----------------------------------------------------------",
        "释放命令（演示完成后务必执行，避免持续计费）:",
        release_cmd,
        "==========================================================",
    ]
    return "\n".join(lines)


def self_verify_cmd(host, port=DEFAULT_PORT, db=0):
    """返回 redis-cli 连通性验证命令（密码用 <password> 占位，不写明文）。"""
    return "redis-cli -h %s -p %s -a <password> PING   # 期望返回 PONG" % (
        host or "<private_ip>",
        port or DEFAULT_PORT,
    )