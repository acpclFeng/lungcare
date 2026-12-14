#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""华为云 RDS v3 客户端封装。

职责：
- 先查后建（find_instance_by_name）
- 创建实例（按需计费，postPaid）
- 轮询实例状态直到 ACTIVE（有界退避，不死循环）
- 确保数据库 / 账号 / 白名单（存在则跳过，幂等）
- 读取内网访问端点（private_ip / port）

依赖官方 SDK：huaweicloudsdkrds / huaweicloudsdkcore
安装：pip install -r requirements.txt
"""
from __future__ import annotations

import time

from rds_common import backoff_delays

try:  # 允许在没有安装 SDK 的环境（如纯逻辑单测）下 import 本模块
    from huaweicloudsdkcore.auth.credentials import BasicCredentials
    from huaweicloudsdkrds.v3 import RdsClient
    from huaweicloudsdkrds.v3.region.rds_region import RdsRegion
    from huaweicloudsdkrds.v3 import (
        ListInstancesRequest,
        CreateInstanceRequest,
        InstanceRequest,
        Datastore,
        Volume,
        ChargeInfo,
        Ha,
        CreateDatabaseRequest,
        DatabaseForCreation,
        CreateDbUserRequest,
        UserForCreation,
        ListDatabasesRequest,
        ListDbUsersRequest,
        DatabaseWithPrivilegeObject,
        AllowDbUserPrivilegeRequest,
        GrantRequest,
        UserWithPrivilege,
    )

    SDK_AVAILABLE = True
    _SDK_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - 仅在缺依赖时命中
    SDK_AVAILABLE = False
    _SDK_IMPORT_ERROR = _exc


ACTIVE_STATES = {"ACTIVE"}
FAILED_STATES = {"FAILED", "ERROR", "FROZEN", "REBOOTING_FAILED"}


def exc_detail(exc):
    """把华为云 SDK 的 ClientRequestException 展开成可读的一行。"""
    parts = [type(exc).__name__]
    for attr in ("status_code", "error_code", "error_msg", "request_id"):
        val = getattr(exc, attr, None)
        if val not in (None, ""):
            parts.append("%s=%s" % (attr, val))
    msg = str(exc).strip()
    if msg and msg not in ("ClientRequestException()",):
        parts.append(msg)
    return " ".join(parts)


def _field(obj, *names, default=None):
    """从 SDK 对象上按候选字段名取第一个非空值（兼容不同 SDK 版本字段命名差异）。"""
    for name in names:
        if obj is None:
            break
        value = getattr(obj, name, None)
        if value not in (None, "", [], {}):
            return value
    return default


def extract_endpoint(instance):
    """从实例对象提取 (private_ip, port)。"""
    private_ip = _field(instance, "private_ips", "private_ip")
    if isinstance(private_ip, (list, tuple)):
        private_ip = private_ip[0] if private_ip else None
    datastore = getattr(instance, "datastore", None)
    port = _field(instance, "port", "db_port")
    if port is None and datastore is not None:
        port = getattr(datastore, "port", None)
    return private_ip, int(port) if port else 3306


class RdsProvisioner:
    """华为云 RDS v3 操作封装。"""

    def __init__(self, ak, sk, region, project_id=None, log=print):
        if not SDK_AVAILABLE:
            raise RuntimeError(
                "未安装华为云 RDS SDK，请先执行：pip install -r requirements.txt\n原始错误：%r"
                % (_SDK_IMPORT_ERROR,)
            )
        self.region = region
        self.log = log
        credentials = BasicCredentials(ak, sk)
        if project_id:
            credentials.project_id = project_id
        self.client = (
            RdsClient.new_builder()
            .with_credentials(credentials)
            .with_region(RdsRegion.value_of(region))
            .build()
        )

    # ---------- 查询 ----------
    def find_instance_by_name(self, name):
        """按实例名精确查找；存在则返回实例对象，否则 None（幂等的「先查」）。"""
        request = ListInstancesRequest(name=name, limit=100)
        response = self.client.list_instances(request)
        for inst in _field(response, "instances", default=[]) or []:
            if getattr(inst, "name", None) == name:
                return inst
        return None

    def _get_instance_by_id(self, instance_id):
        request = ListInstancesRequest(id=instance_id, limit=1)
        response = self.client.list_instances(request)
        instances = _field(response, "instances", default=[]) or []
        return instances[0] if instances else None

    def check_flavor_available(self, spec, db_version="8.0"):
        """在线校验规格在目标 region 是否可售。SDK 不支持时返回 True（创建时兜底）。"""
        try:
            from huaweicloudsdkrds.v3 import ListFlavorsRequest
        except Exception:
            self.log("  ! 当前 SDK 无 ListFlavorsRequest，跳过在线规格校验")
            return True
        try:
            request = ListFlavorsRequest(database_name="MySQL", version_name=db_version)
            response = self.client.list_flavors(request)
            flavors = _field(response, "flavors", default=[]) or []
            codes = []
            for flavor in flavors:
                code = _field(flavor, "code", "spec_code", "specCode")
                if code:
                    codes.append(code)
            if not codes:
                return True
            if spec in codes:
                return True
            self.log("  ! 规格 %s 不在可售列表，样例：%s" % (spec, ", ".join(codes[:8])))
            return False
        except Exception as exc:  # 权限/接口差异时不要阻塞主流程
            self.log("  ! 在线规格校验异常（忽略，继续创建）：%r" % (exc,))
            return True

    # ---------- 创建 ----------
    def create_instance(
        self,
        name,
        spec,
        storage_gb,
        vpc_id,
        subnet_id,
        security_group_id,
        availability_zone,
        db_version="8.0",
        password=None,
    ):
        """创建按需(postPaid) RDS for MySQL 单实例。"""
        body = InstanceRequest(
            name=name,
            datastore=Datastore(type="MySQL", version=db_version),
            flavor_ref=spec,
            volume=Volume(type="CLOUDSSD", size=int(storage_gb)),
            region=self.region,
            availability_zone=availability_zone,
            vpc_id=vpc_id,
            subnet_id=subnet_id,
            security_group_id=security_group_id,
            ha=Ha(mode="single"),
            charge_info=ChargeInfo(charge_mode="postPaid"),  # 硬性约束：按需
            password=password,
        )
        request = CreateInstanceRequest(body=body)
        response = self.client.create_instance(request)
        instance_id = _field(response, "instance", "id", default=None)
        if not instance_id and getattr(response, "instance", None) is not None:
            instance_id = getattr(response.instance, "id", None)
        if not instance_id:
            instance_id = _field(response, "id")
        return instance_id

    # ---------- 轮询 ----------
    def wait_until_active(self, instance_id, timeout_seconds=1200, max_attempts=20):
        """有界轮询实例状态直到 ACTIVE。超时/失败即抛错，绝不无限等待。"""
        delays = backoff_delays(initial=10, factor=2, max_delay=60, max_attempts=max_attempts)
        started = time.time()
        last_status = "UNKNOWN"
        for attempt, delay in enumerate(delays, start=1):
            instance = self._get_instance_by_id(instance_id)
            last_status = getattr(instance, "status", "UNKNOWN") if instance else "NOT_FOUND"
            self.log(
                "  第 %d/%d 次探测：实例状态 = %s（已等待 %ds）"
                % (attempt, len(delays), last_status, int(time.time() - started))
            )
            if last_status in ACTIVE_STATES:
                return instance
            if last_status in FAILED_STATES:
                raise RuntimeError("实例进入异常状态 %s，请到控制台排查" % last_status)
            if time.time() - started > timeout_seconds:
                raise TimeoutError(
                    "等待实例 ACTIVE 超时（> %ds，最后状态 %s）" % (timeout_seconds, last_status)
                )
            if attempt < len(delays):
                time.sleep(delay)
        raise TimeoutError("达到最大轮询次数仍未 ACTIVE（最后状态 %s）" % last_status)

    # ---------- 幂等的库 / 账号 / 白名单 ----------
    def ensure_database(self, instance_id, db_name):
        """库不存在则创建（字符集 utf8mb4），存在则跳过。返回 True 表示新建。"""
        existing = set()
        try:
            resp = self.client.list_databases(
                ListDatabasesRequest(instance_id=instance_id, page=1, limit=100))
            for db in _field(resp, "databases", default=[]) or []:
                existing.add(getattr(db, "name", None))
        except Exception as exc:
            self.log("  ! 查询数据库列表失败（继续尝试创建）：%s" % exc_detail(exc))
        if db_name in existing:
            self.log("  = 数据库 %s 已存在，跳过创建" % db_name)
            return False
        body = DatabaseForCreation(name=db_name, character_set="utf8mb4")
        self.client.create_database(CreateDatabaseRequest(instance_id=instance_id, body=body))
        self.log("  + 已创建数据库 %s（utf8mb4）" % db_name)
        return True

    def ensure_db_user(self, instance_id, db_user, password, db_name=None):
        """账号不存在则创建（同时授予 db_name 读写权限），存在则跳过创建。返回 True 表示新建。"""
        existing = set()
        try:
            resp = self.client.list_db_users(
                ListDbUsersRequest(instance_id=instance_id, page=1, limit=100))
            for user in _field(resp, "users", default=[]) or []:
                existing.add(getattr(user, "name", None))
        except Exception as exc:
            self.log("  ! 查询账号列表失败（继续尝试创建）：%s" % exc_detail(exc))
        created = False
        if db_user in existing:
            self.log("  = 账号 %s 已存在，跳过创建" % db_user)
        else:
            kwargs = {"name": db_user, "password": password}
            if db_name:
                kwargs["databases"] = [DatabaseWithPrivilegeObject(name=db_name, readonly=False)]
            body = UserForCreation(**kwargs)
            self.client.create_db_user(CreateDbUserRequest(instance_id=instance_id, body=body))
            self.log("  + 已创建账号 %s" % db_user)
            created = True
        if db_name:
            self.ensure_privilege(instance_id, db_name, db_user)
        return created

    def ensure_privilege(self, instance_id, db_name, db_user):
        """确保账号对指定库有读写权限（幂等，已授权时接口不报错）。"""
        try:
            self.client.allow_db_user_privilege(
                AllowDbUserPrivilegeRequest(
                    instance_id=instance_id,
                    body=GrantRequest(
                        db_name=db_name,
                        users=[UserWithPrivilege(name=db_user, readonly=False)],
                    ),
                )
            )
            self.log("  + 已确保账号 %s 对库 %s 有读写权限" % (db_user, db_name))
            return True
        except Exception as exc:
            self.log("  ! 授权账号 %s 访问库 %s 失败（可在控制台手动授权）：%s"
                     % (db_user, db_name, exc_detail(exc)))
            return False

    def ensure_whitelist(self, instance_id, cidr):
        """确保实例白名单放行 cidr（幂等）。

        RDS v3 SDK 不同版本白名单接口命名可能不同，这里做能力探测：
        找到可用的 IP 组接口则更新；否则给出明确人工指引而不中断主流程。
        """
        import huaweicloudsdkrds.v3 as v3

        for method_name in (
            "update_ip_group",
            "create_or_update_ip_group",
            "batch_update_ip_group",
        ):
            if not hasattr(self.client, method_name):
                continue
            # 找到请求构造函数
            req_cls = None
            for cand in (
                "UpdateIpGroupRequest",
                "CreateOrUpdateIpGroupRequest",
                "BatchUpdateIpGroupRequest",
            ):
                req_cls = getattr(v3, cand, None)
                if req_cls is not None:
                    break
            if req_cls is None:
                continue
            try:
                body_cls = getattr(v3, "UpdateIpGroupRequestBody", None)
                if body_cls is not None:
                    body = body_cls(instance_id=instance_id, ips=[cidr]) if _accepts(
                        body_cls, "instance_id"
                    ) else body_cls(ips=[cidr])
                    req = req_cls(instance_id=instance_id, body=body)
                else:
                    req = req_cls(instance_id=instance_id, ips=[cidr])
                getattr(self.client, method_name)(req)
                self.log("  + 白名单已放行 %s" % cidr)
                return True
            except Exception as exc:
                self.log("  ! 通过 %s 更新白名单失败：%r" % (method_name, exc))
                break

        self.log(
            "  ! 当前 SDK 未提供可识别的 RDS 白名单接口，请确认实例 %s 的安全组/白名单已放行 %s"
            % (instance_id, cidr)
        )
        return False


def _accepts(cls, field_name):
    """粗略判断请求体构造函数是否接受某个关键字（用于兼容不同 SDK 签名）。"""
    try:
        import inspect

        params = inspect.signature(cls).parameters
        return field_name in params
    except Exception:
        return False
