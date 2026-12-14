#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rds-provision 纯逻辑工具（不依赖华为云 SDK，可离线单元测试）。

包含：
- 入参校验（实例名 / region / 规格 / 存储 / 库名 / 账号 / 密码强度 / 白名单 CIDR）
- DSN 连接串拼接（user / password 做 URL 编码）
- 轮询退避序列（有界、封顶，避免死循环）
- env 文件幂等写入（只更新指定 key，保留其它配置）
- 创建摘要格式化
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import quote

# RDS for MySQL 只允许按需计费（硬性约束：绝不默认包年包月）
CHARGE_MODE_POSTPAID = "postPaid"

# 禁止的白名单网段（硬性约束：不允许全网段放行）
FORBIDDEN_CIDRS = {"0.0.0.0/0", "::/0"}

# 系统库名，禁止作为业务库创建
RESERVED_DBS = {"mysql", "information_schema", "performance_schema", "sys"}


class ValidationError(ValueError):
    """入参校验失败时抛出。"""


def validate_instance_name(name):
    """RDS 实例名：4~64 位，字母开头，仅含字母/数字/下划线/连字符，不能以连字符结尾。"""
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
    """region 形如 cn-east-3。"""
    if not isinstance(region, str) or not region:
        raise ValidationError("region 不能为空")
    if not re.match(r"^[a-z]{2}(-[a-z]+)+-\d+$", region):
        raise ValidationError("region 格式非法（示例 cn-east-3）：%s" % region)
    return region


def validate_spec(spec):
    """规格 code 形如 rds.mysql.x1.large.2（在线可售性由 API 二次校验）。"""
    if not isinstance(spec, str) or not spec:
        raise ValidationError("spec 不能为空")
    if not re.match(r"^rds\.mysql\.[a-z0-9]+\.[a-z0-9]+\.\d+$", spec):
        raise ValidationError("spec 格式非法（示例 rds.mysql.x1.large.2）：%s" % spec)
    return spec


def validate_storage_gb(storage_gb):
    """云盘容量：>=40GB，10 的整数倍，<=4000GB。"""
    try:
        n = int(storage_gb)
    except (TypeError, ValueError) as exc:
        raise ValidationError("storage_gb 必须是整数：%r" % (storage_gb,)) from exc
    if n < 40:
        raise ValidationError("storage_gb 不能小于 40GB，当前 %d" % n)
    if n % 10 != 0:
        raise ValidationError("storage_gb 需为 10 的整数倍，当前 %d" % n)
    if n > 4000:
        raise ValidationError("storage_gb 不能超过 4000GB，当前 %d" % n)
    return n


def validate_db_name(name):
    """默认库名：1~64 位，字母开头，仅字母/数字/下划线，禁止系统库名。"""
    if not isinstance(name, str) or not name:
        raise ValidationError("db_name 不能为空")
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,63}$", name):
        raise ValidationError("db_name 需字母开头、仅含字母/数字/下划线且不超过 64 位：%s" % name)
    if name.lower() in RESERVED_DBS:
        raise ValidationError("db_name 不能使用系统库名：%s" % name)
    return name


def validate_db_user(user):
    """数据库账号：1~32 位，字母开头，仅字母/数字/下划线，禁止 root。"""
    if not isinstance(user, str) or not user:
        raise ValidationError("db_user 不能为空")
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,31}$", user):
        raise ValidationError("db_user 需字母开头、仅含字母/数字/下划线且不超过 32 位：%s" % user)
    if user.lower() == "root":
        raise ValidationError("db_user 不能为 root，请使用业务账号")
    return user


def validate_password(password):
    """密码强度：8~32 位，且至少包含大写/小写/数字/特殊字符中的 3 类。"""
    if not isinstance(password, str) or not password:
        raise ValidationError("db_password 不能为空（必须运行时输入，不允许硬编码）")
    if not (8 <= len(password) <= 32):
        raise ValidationError("db_password 长度须为 8~32，当前 %d" % len(password))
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
        raise ValidationError("db_password 需至少包含大写/小写/数字/特殊字符中的 3 类")
    return password


def validate_whitelist_cidr(cidr):
    """白名单 CIDR：合法网段，且禁止 0.0.0.0/0、::/0 等全放行网段。"""
    if not isinstance(cidr, str) or not cidr.strip():
        raise ValidationError("whitelist_cidr 不能为空")
    cidr = cidr.strip()
    if cidr in FORBIDDEN_CIDRS:
        raise ValidationError("whitelist_cidr 不允许使用 %s（会把数据库暴露到全网）" % cidr)
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise ValidationError("whitelist_cidr 不是合法 CIDR：%s" % exc) from exc
    if net.prefixlen == 0:
        raise ValidationError("whitelist_cidr 不允许前缀长度为 0 的全网段")
    return str(net)


def build_dsn(user, password, host, port, db_name):
    """拼接 SQLAlchemy 连接串：mysql+pymysql://{user}:{pwd}@{host}:{port}/{db}?charset=utf8mb4。"""
    if not host:
        raise ValidationError("构建连接串失败：host（内网地址）为空")
    return "mysql+pymysql://%s:%s@%s:%d/%s?charset=utf8mb4" % (
        quote(str(user), safe=""),
        quote(str(password), safe=""),
        host,
        int(port or 3306),
        db_name,
    )


def backoff_delays(initial=10, factor=2, max_delay=60, max_attempts=20):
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
    """渲染写入 env 的配置块（键值对文本）。"""
    keys = [
        ("RDS_INSTANCE_ID", info.get("instance_id")),
        ("RDS_INSTANCE_NAME", info.get("instance_name")),
        ("RDS_REGION", info.get("region")),
        ("RDS_PRIVATE_IP", info.get("private_ip")),
        ("RDS_PORT", info.get("port")),
        ("RDS_BILLING", info.get("billing")),
        ("RDS_DB_NAME", info.get("db_name")),
        ("RDS_DB_USER", info.get("db_user")),
        ("DATABASE_URL", info.get("dsn")),
    ]
    lines = ["# ==== 由 rds-provision 技能生成，请人工确认后再合并到项目 .env ===="]
    for k, v in keys:
        if v is not None:
            lines.append("%s=%s" % (k, v))
    return "\n".join(lines) + "\n"


def upsert_env_file(path, kv_pairs, header="# ==== managed by rds-provision ===="):
    """幂等写入 env 文件：仅更新/追加给定 key，保留文件中的其它配置。返回绝对路径。"""
    p = Path(path).expanduser()
    kv_pairs = dict(kv_pairs)
    existing_lines = []
    if p.exists():
        existing_lines = p.read_text(encoding="utf-8").splitlines()

    seen = set()
    out = []
    header_written = False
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
    """生成一条释放命令提示（防止忘记删除实例）。"""
    return (
        "hcloud RDS DeleteInstance --cli-region=%s --instance_id=%s\n"
        "# 等价的 RDS v3 API：DELETE /v3/{project_id}/instances/%s  (实例名 %s)"
        % (region, instance_id, instance_id, instance_name)
    )


def format_summary(info):
    """格式化「创建摘要」，方便录屏核对。"""
    release_cmd = info.get("release_cmd") or build_release_hint(
        info.get("instance_id"), info.get("region"), info.get("instance_name")
    )
    lines = [
        "==================== RDS 创建摘要 ====================",
        "实例名称   : %s" % info.get("instance_name"),
        "实例 ID    : %s" % info.get("instance_id"),
        "内网地址   : %s" % info.get("private_ip"),
        "端口       : %s" % info.get("port"),
        "计费方式   : %s（按需）" % info.get("billing"),
        "规格       : %s" % info.get("spec"),
        "存储       : %s GB" % info.get("storage_gb"),
        "默认库     : %s" % info.get("db_name"),
        "账号       : %s" % info.get("db_user"),
        "连接串     : %s" % info.get("dsn"),
        "env 已写入 : %s" % info.get("env_file"),
        "----------------------------------------------------",
        "释放命令（演示完成后务必执行，避免持续计费）:",
        release_cmd,
        "====================================================",
    ]
    return "\n".join(lines)