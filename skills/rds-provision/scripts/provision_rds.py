#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rds-provision 主入口：按指定参数开通 / 复用一台华为云 RDS for MySQL 实例，
并把连接串写回 env 文件（默认 ~/lungcare.env，不直接改项目 .env）。

七步流程（每步都会打印「正在做什么」，便于录屏）：
  1. 校验入参
  2. 先查后建：已存在则复用，否则调用 RDS 创建 API（计费方式固定按需 postPaid）
  3. 轮询实例状态直到 ACTIVE（有界退避 + 超时）
  4. 确保数据库 / 账号 / 白名单（存在则跳过）
  5. 输出连接串
  6. 写入 env 文件
  7. 打印创建摘要（含释放命令）

示例：
  set HUAWEICLOUD_SDK_AK=xxx
  set HUAWEICLOUD_SDK_SK=xxx
  set RDS_DB_PASSWORD=StrongPwd#123
  python provision_rds.py --instance-name rds-6525 --region cn-east-3 ^
      --spec rds.mysql.x1.large.2 --storage-gb 40 --db-name lungcare ^
      --db-user lungcare --whitelist-cidr 192.168.0.0/24 --env-file ~/lungcare.env
"""
from __future__ import annotations

import argparse
import os
import sys

from rds_common import (
    CHARGE_MODE_POSTPAID,
    ValidationError,
    build_dsn,
    format_summary,
    render_env_block,
    upsert_env_file,
    validate_db_name,
    validate_db_user,
    validate_instance_name,
    validate_password,
    validate_region,
    validate_spec,
    validate_storage_gb,
    validate_whitelist_cidr,
)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="provision_rds",
        description="按指定参数开通/复用华为云 RDS for MySQL，并写回连接串到 env 文件",
    )
    parser.add_argument("--instance-name", required=True, help="实例名，例如 rds-6525")
    parser.add_argument("--region", required=True, help="region，例如 cn-east-3")
    parser.add_argument("--spec", default="rds.mysql.x1.large.2", help="规格 code（默认 2U4G 独享）")
    parser.add_argument("--storage-gb", default=40, type=int, help="云盘容量 GB（默认 40）")
    parser.add_argument("--db-name", default="lungcare", help="默认库名")
    parser.add_argument("--db-user", default="lungcare", help="数据库账号")
    parser.add_argument("--whitelist-cidr", required=True, help="白名单 CIDR，仅放行内网段")
    parser.add_argument("--db-version", default="8.0", help="MySQL 版本（默认 8.0）")
    parser.add_argument("--env-file", default="~/lungcare.env", help="连接串输出文件（默认 ~/lungcare.env）")
    # 新建实例时才需要的网络参数；复用已有实例时无需提供
    parser.add_argument("--vpc-id", default=None, help="新建实例所需的 VPC ID")
    parser.add_argument("--subnet-id", default=None, help="新建实例所需的子网 ID")
    parser.add_argument("--security-group-id", default=None, help="新建实例所需的安全组 ID")
    parser.add_argument("--availability-zone", default=None, help="新建实例所需的可用区")
    parser.add_argument("--private-ip", default=None, help="仅 dry-run 使用：模拟内网地址")
    parser.add_argument("--port", default=3306, type=int, help="仅 dry-run 使用：模拟端口")
    parser.add_argument("--timeout", default=1200, type=int, help="等待 ACTIVE 的总超时秒数（默认 1200）")
    # 凭据：优先环境变量，避免命令行留痕
    parser.add_argument("--ak", default=None, help="AK（建议改用环境变量 HUAWEICLOUD_SDK_AK）")
    parser.add_argument("--sk", default=None, help="SK（建议改用环境变量 HUAWEICLOUD_SDK_SK）")
    parser.add_argument("--project-id", default=None, help="项目 ID（可选）")
    # 密码：优先环境变量 RDS_DB_PASSWORD，其次交互输入；命令行传参仅用于 dry-run/测试
    parser.add_argument("--db-password", default=None, help="数据库密码（仅 dry-run/测试，生产请用环境变量）")
    parser.add_argument("--dry-run", action="store_true", help="只做校验与拼接，不调用云 API（离线自测）")
    return parser


def resolve_password(args):
    if args.db_password:
        return args.db_password
    env_pwd = os.environ.get("RDS_DB_PASSWORD")
    if env_pwd:
        return env_pwd
    if args.dry_run:
        return "DryRun_Placeholder1"
    import getpass

    return getpass.getpass("请输入数据库账号密码（不回显、不落盘）：")


def resolve_credentials(args):
    ak = args.ak or os.environ.get("HUAWEICLOUD_SDK_AK")
    sk = args.sk or os.environ.get("HUAWEICLOUD_SDK_SK")
    return ak, sk


def main(argv=None):
    args = build_parser().parse_args(argv)
    log = print

    try:
        # 1. 校验入参
        log("[1/7] 正在校验入参 ...")
        name = validate_instance_name(args.instance_name)
        region = validate_region(args.region)
        spec = validate_spec(args.spec)
        storage_gb = validate_storage_gb(args.storage_gb)
        db_name = validate_db_name(args.db_name)
        db_user = validate_db_user(args.db_user)
        password = resolve_password(args)
        validate_password(password)
        cidr = validate_whitelist_cidr(args.whitelist_cidr)
        log("      ✓ 入参校验通过；计费方式固定为「按需 %s」，白名单仅放行 %s" % (CHARGE_MODE_POSTPAID, cidr))

        # dry-run：不触网，直接用模拟端点完成后续拼接
        if args.dry_run:
            log("[2/7] (dry-run) 跳过创建 API，模拟复用/创建实例 ...")
            instance_id = "dry-run-instance-id"
            private_ip = args.private_ip or "127.0.0.1"
            port = args.port
            log("[3/7] (dry-run) 跳过等待实例 ACTIVE")
            log("[4/7] (dry-run) 跳过建库 / 建账号 / 白名单")
        else:
            from rds_client import RdsProvisioner, extract_endpoint

            ak, sk = resolve_credentials(args)
            if not ak or not sk:
                raise ValidationError("缺少 AK/SK，请设置环境变量 HUAWEICLOUD_SDK_AK / HUAWEICLOUD_SDK_SK")

            prov = RdsProvisioner(ak, sk, region, project_id=args.project_id, log=log)

            # 2. 先查后建
            log("[2/7] 正在查询实例是否已存在（先查后建）...")
            prov.check_flavor_available(spec, args.db_version)
            existing = prov.find_instance_by_name(name)
            if existing is not None:
                instance_id = getattr(existing, "id", None)
                private_ip, port = extract_endpoint(existing)
                log(
                    "      ✓ 检测到实例 %s 已存在（ID=%s），复用内网地址 %s:%s，不新建"
                    % (name, instance_id, private_ip, port)
                )
                log("[3/7] 实例已 ACTIVE，跳过创建与轮询")
            else:
                log("      未发现同名实例，准备创建（按需 postPaid）...")
                missing = [k for k in ("vpc_id", "subnet_id", "security_group_id", "availability_zone") if not getattr(args, k)]
                if missing:
                    raise ValidationError(
                        "创建新实例需要网络参数：%s（复用已有实例则无需提供）"
                        % ", ".join("--" + m.replace("_", "-") for m in missing)
                    )
                instance_id = prov.create_instance(
                    name=name,
                    spec=spec,
                    storage_gb=storage_gb,
                    vpc_id=args.vpc_id,
                    subnet_id=args.subnet_id,
                    security_group_id=args.security_group_id,
                    availability_zone=args.availability_zone,
                    db_version=args.db_version,
                    password=password,
                )
                log("      ✓ 已提交创建请求，实例 ID=%s" % instance_id)
                # 3. 轮询
                log("[3/7] 正在等待实例状态变为 ACTIVE（有界退避，超时 %ds）..." % args.timeout)
                inst = prov.wait_until_active(instance_id, timeout_seconds=args.timeout)
                private_ip, port = extract_endpoint(inst)
                log("      ✓ 实例已 ACTIVE：%s:%s" % (private_ip, port))

            # 4. 库 / 账号 / 白名单
            log("[4/7] 正在确保数据库 / 账号 / 白名单（存在则跳过）...")
            prov.ensure_database(instance_id, db_name)
            prov.ensure_db_user(instance_id, db_user, password, db_name=db_name)
            prov.ensure_whitelist(instance_id, cidr)

        # 5. 连接串
        log("[5/7] 正在生成连接串 ...")
        dsn = build_dsn(db_user, password, private_ip, port, db_name)
        log("      ✓ %s" % dsn)

        # 6. 写 env
        log("[6/7] 正在写入连接串到 %s（不直接改项目 .env）..." % args.env_file)
        info = {
            "instance_id": instance_id,
            "instance_name": name,
            "region": region,
            "private_ip": private_ip,
            "port": port,
            "billing": CHARGE_MODE_POSTPAID,
            "spec": spec,
            "storage_gb": storage_gb,
            "db_name": db_name,
            "db_user": db_user,
            "dsn": dsn,
        }
        env_kv = {}
        for line in render_env_block(info).splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, val = line.split("=", 1)
                env_kv[key] = val
        written = upsert_env_file(args.env_file, env_kv)
        info["env_file"] = written
        log("      ✓ 已写入 %s，请人工确认后再合并到项目 .env" % written)

        # 7. 摘要
        log("[7/7] 创建摘要：")
        log(format_summary(info))
        return 0

    except (ValidationError, TimeoutError) as exc:
        log("\n[失败] 参数/流程错误：%s" % exc)
        return 2
    except Exception as exc:  # noqa: BLE001 - 顶层兜底，保证可重复执行
        try:
            from rds_client import exc_detail
            log("\n[失败] 执行异常：%s" % exc_detail(exc))
        except Exception:
            log("\n[失败] 执行异常：%r" % (exc,))
        return 1


if __name__ == "__main__":
    sys.exit(main())
