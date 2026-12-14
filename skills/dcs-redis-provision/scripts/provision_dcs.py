#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dcs-redis-provision 主入口：在指定 region（默认华东-上海一 cn-east-3）按需开通一台
最小规格的华为云 DCS Redis 实例，并输出内网连接信息。

七步流程（每步都会打印「正在做什么」，便于录屏）：
  1. 校验入参
  2. 查询可售规格（挑当前 region 最小可用单机规格）+ 先查后建
  3. 按需(postPaid) 创建实例并轮询状态直到 RUNNING（有界退避 + 超时）
  4. 检查/补齐安全组：ECS 内网段 -> TCP:6379
  5. 生成内网连接信息（连接串，密码遮罩）
  6. 写入非敏感配置到 env 文件（不含明文密码）
  7. 打印创建摘要（含释放命令）

示例（Windows CMD）：
  set HUAWEICLOUD_SDK_AK=xxx
  set HUAWEICLOUD_SDK_SK=xxx
  set DCS_REDIS_PASSWORD=Str0ng#Pass1
  python provision_dcs.py --instance-name lungcare-redis --region cn-east-3 ^
      --vpc-id <vpc_id> --subnet-id <subnet_id> --security-group-id <sg_id> ^
      --client-cidr 192.168.0.0/24
"""
from __future__ import annotations

import argparse
import re
import os
import sys

from dcs_common import (
    CHARGE_MODE_POSTPAID,
    ValidationError,
    build_redis_url,
    build_release_hint,
    format_summary,
    mask_redis_url,
    render_env_block,
    render_url_template,
    select_smallest_flavor,
    upsert_env_file,
    validate_capacity,
    validate_client_cidr,
    validate_engine,
    validate_engine_version,
    validate_instance_name,
    validate_instance_type,
    validate_password,
    validate_region,
)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="provision_dcs",
        description="在指定 region 按需开通最小规格的华为云 DCS Redis 实例并输出内网连接信息",
    )
    parser.add_argument("--instance-name", default="lungcare-redis", help="实例名（默认 lungcare-redis）")
    parser.add_argument("--region", default="cn-east-3", help="region（默认 cn-east-3 华东-上海一）")
    parser.add_argument("--engine", default="Redis", help="引擎（默认 Redis）")
    parser.add_argument("--engine-version", default="5.0", help="引擎版本（默认 5.0）")
    parser.add_argument("--instance-type", default="single",
                        help="实例类型 single/ha/cluster/proxy（默认 single 单机）")
    parser.add_argument("--capacity", default=None,
                        help="指定容量GB；默认自动取当前 region 最小可售单机规格")
    # 新建实例所需的网络参数（与 ECS 同 VPC/子网）；复用已有实例无需提供
    parser.add_argument("--vpc-id", default=None, help="VPC ID（与 ECS 同一 VPC）")
    parser.add_argument("--subnet-id", default=None, help="子网 ID（与 ECS 同一子网）")
    parser.add_argument("--security-group-id", default=None, help="安全组 ID（需放行 ECS 内网段访问 6379）")
    parser.add_argument("--client-cidr", default="192.168.0.0/24",
                        help="放行访问 6379 的客户端网段（默认 ECS 内网段 192.168.0.0/24）")
    parser.add_argument("--port", default=6379, type=int, help="Redis 端口（默认 6379）")
    parser.add_argument("--timeout", default=900, type=int, help="等待 RUNNING 的总超时秒数（默认 900）")
    parser.add_argument("--env-file", default="~/lungcare.env",
                        help="非敏感连接信息输出文件（默认 ~/lungcare.env，不写明文密码）")
    # 凭据：优先环境变量，避免命令行留痕
    parser.add_argument("--ak", default=None, help="AK（建议改用环境变量 HUAWEICLOUD_SDK_AK）")
    parser.add_argument("--sk", default=None, help="SK（建议改用环境变量 HUAWEICLOUD_SDK_SK）")
    parser.add_argument("--project-id", default=None, help="项目 ID（可选）")
    # 密码：优先环境变量 DCS_REDIS_PASSWORD，其次交互输入；命令行仅用于 dry-run/测试
    parser.add_argument("--password", default=None,
                        help="Redis 密码（仅 dry-run/测试；生产请用环境变量 DCS_REDIS_PASSWORD）")
    parser.add_argument("--private-ip", default=None, help="仅 dry-run：模拟内网地址")
    parser.add_argument("--skip-security-group", action="store_true", help="跳过安全组补齐检查")
    parser.add_argument("--dry-run", action="store_true", help="只做校验与拼接，不调用云 API（离线自测）")
    return parser


def resolve_password(args):
    if args.password:
        return args.password
    env_pwd = os.environ.get("DCS_REDIS_PASSWORD")
    if env_pwd:
        return env_pwd
    if args.dry_run:
        return "DryRun#Placeholder1"
    import getpass

    return getpass.getpass("请输入 Redis 密码（不回显、不落盘）：")


def resolve_credentials(args):
    ak = args.ak or os.environ.get("HUAWEICLOUD_SDK_AK")
    sk = args.sk or os.environ.get("HUAWEICLOUD_SDK_SK")
    return ak, sk


def _field_id(instance):
    for name in ("instance_id", "id"):
        val = getattr(instance, name, None)
        if val:
            return val
    return None


def _field(obj, *names, default=None):
    for name in names:
        if obj is None:
            break
        val = getattr(obj, name, None)
        if val not in (None, "", [], {}):
            return val
    return default


def main(argv=None):
    args = build_parser().parse_args(argv)
    log = print

    try:
        # 1. 校验入参
        log("[1/7] 正在校验入参 ...")
        name = validate_instance_name(args.instance_name)
        region = validate_region(args.region)
        engine = validate_engine(args.engine)
        version = validate_engine_version(args.engine_version)
        itype = validate_instance_type(args.instance_type)
        capacity = validate_capacity(args.capacity)
        password = resolve_password(args)
        validate_password(password)
        cidr = validate_client_cidr(args.client_cidr)
        log(
            "      ✓ 校验通过；计费固定「按需 %s」、实例类型 %s、放行 6379 来源 %s"
            % (CHARGE_MODE_POSTPAID, itype, cidr)
        )

        if args.dry_run:
            # 离线自检：用模拟规格 + 模拟端点跑完后续拼接，不触网
            log("[2/7] (dry-run) 模拟查询可售规格并挑选最小单机规格 ...")
            flavors = [
                {"spec_code": "redis.single.xu1.tiny.0.125", "capacity": 0.125,
                 "cache_mode": itype, "engine": engine, "engine_version": version,
                 "az_codes": ["cn-east-3a"]},
                {"spec_code": "redis.single.xu1.small.1", "capacity": 1,
                 "cache_mode": itype, "engine": engine, "engine_version": version,
                 "az_codes": ["cn-east-3a"]},
            ]
            chosen = select_smallest_flavor(flavors, itype, capacity)
            instance_id = "dry-run-instance-id"
            private_ip = args.private_ip or "192.168.0.162"
            port = args.port
            sg_id = args.security_group_id or "dry-run-sg-id"
            log("      (dry-run) 选中规格=%s 容量=%sGB 可用区=%s"
                % (chosen["spec_code"], chosen["capacity"], ",".join(chosen["az_codes"])))
            log("[3/7] (dry-run) 跳过创建与轮询 RUNNING")
            log("[4/7] (dry-run) 跳过安全组补齐（目标：安全组 %s 放行 %s -> TCP:%s）"
                % (sg_id, cidr, port))
        else:
            from dcs_client import DcsProvisioner, extract_endpoint

            ak, sk = resolve_credentials(args)
            if not ak or not sk:
                raise ValidationError("缺少 AK/SK，请设置环境变量 HUAWEICLOUD_SDK_AK / HUAWEICLOUD_SDK_SK")

            prov = DcsProvisioner(ak, sk, region, project_id=args.project_id, log=log)

            # 2. 查询可售规格（最小可用单机） + 先查后建
            log("[2/7] 正在查询可售规格并先查后建 ...")
            flavors = prov.list_flavors(engine, version, itype)
            log("      可售规格 %d 个，挑选最小可用单机规格 ..." % len(flavors))
            chosen = select_smallest_flavor(flavors, itype, capacity)
            if not chosen:
                raise ValidationError(
                    "当前 region=%s 无可用 %s 规格（engine=%s version=%s）；"
                    "请检查库存或调整 --instance-type/--engine-version"
                    % (region, itype, engine, version)
                )
            _valid_az = [c for c in chosen["az_codes"]
                         if re.match(r"^[a-z][a-z0-9-]*-\d+[a-z]$", c)]
            if not _valid_az:
                raise ValidationError("规格 %s 返回的可用区代码无有效值：%s"
                                      % (chosen["spec_code"], chosen["az_codes"]))
            chosen["az_codes"] = _valid_az[:1]   # 单机实例只传一个可用区
            log("      ✓ 选中规格=%s 容量=%sGB 可用区=%s"
                % (chosen["spec_code"], chosen["capacity"], ",".join(chosen["az_codes"])))

            existing = prov.find_instance_by_name(name)
            if existing is not None:
                instance_id = _field_id(existing)
                private_ip, port = extract_endpoint(existing)
                sg_id = _field(existing, "security_group_id", default=args.security_group_id)
                log("      ✓ 检测到实例 %s 已存在（ID=%s），复用内网地址 %s:%s，不新建"
                    % (name, instance_id, private_ip, port))
                log("[3/7] 实例已存在，跳过创建与轮询")
            else:
                missing = [k for k in ("vpc_id", "subnet_id", "security_group_id")
                           if not getattr(args, k)]
                if missing:
                    raise ValidationError(
                        "创建新实例需要网络参数：%s（复用已有实例则无需提供）"
                        % ", ".join("--" + m.replace("_", "-") for m in missing)
                    )
                log("      未发现同名实例，按需(%s)创建单机最小规格 ..." % CHARGE_MODE_POSTPAID)
                instance_id = prov.create_instance(
                    name=name, engine=engine, engine_version=version,
                    capacity=chosen["capacity"], spec_code=chosen["spec_code"],
                    az_codes=chosen["az_codes"], vpc_id=args.vpc_id, subnet_id=args.subnet_id,
                    security_group_id=args.security_group_id, password=password, port=args.port,
                )
                log("      ✓ 已提交创建请求，实例 ID=%s" % instance_id)
                log("[3/7] 正在等待实例状态变为 RUNNING（有界退避，超时 %ds）..." % args.timeout)
                inst = prov.wait_until_running(instance_id, timeout_seconds=args.timeout)
                private_ip, port = extract_endpoint(inst)
                sg_id = args.security_group_id
                log("      ✓ 实例已 RUNNING：%s:%s" % (private_ip, port))

            # 4. 安全组
            if args.skip_security_group:
                log("[4/7] 已按 --skip-security-group 跳过安全组补齐")
            else:
                log("[4/7] 正在检查/补齐安全组 %s 放行 %s -> TCP:%s ..." % (sg_id, cidr, port))
                ok = prov.ensure_security_group_rule(sg_id, cidr, port)
                log("      %s 安全组放行 %s -> TCP:%s"
                    % ("✓ 已确认" if ok else "! 需人工确认", cidr, port))

        # 5. 连接串
        log("[5/7] 正在生成内网连接信息 ...")
        redis_url = build_redis_url(password, private_ip, port)
        url_template = render_url_template(private_ip, port)
        log("      ✓ 内网地址 %s:%s，连接串 %s（密码已遮罩）"
            % (private_ip, port, mask_redis_url(redis_url)))

        # 6. env（非敏感）
        log("[6/7] 正在写入非敏感配置到 %s（不写明文密码）..." % args.env_file)
        info = {
            "instance_id": instance_id,
            "instance_name": name,
            "region": region,
            "private_ip": private_ip,
            "port": port,
            "billing": CHARGE_MODE_POSTPAID,
            "instance_type": itype,
            "spec_code": chosen["spec_code"] if chosen else None,
            "capacity_gb": chosen["capacity"] if chosen else capacity,
            "redis_url": redis_url,
            "url_template": url_template,
        }
        env_kv = {}
        for line in render_env_block(info).splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, val = line.split("=", 1)
                env_kv[key] = val
        written = upsert_env_file(args.env_file, env_kv)
        info["env_file"] = written
        log("      ✓ 已写入 %s（仅实例元数据 + 占位连接串，不含密码）" % written)

        # 7. 摘要
        log("[7/7] 创建摘要：")
        log(format_summary(info))
        return 0

    except (ValidationError, TimeoutError) as exc:
        log("\n[失败] 参数/流程错误：%s" % exc)
        return 2
    except Exception as exc:  # noqa: BLE001 - 顶层兜底，保证可重复执行
        try:
            from dcs_client import exc_detail

            log("\n[失败] 执行异常：%s" % exc_detail(exc))
        except Exception:
            log("\n[失败] 执行异常：%r" % (exc,))
        return 1


if __name__ == "__main__":
    sys.exit(main())