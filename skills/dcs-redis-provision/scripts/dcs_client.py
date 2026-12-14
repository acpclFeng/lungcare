#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""华为云 DCS (Redis) v2 客户端封装。

职责：
- 先查后建（find_instance_by_name）
- 查询当前 region 可售规格（list_flavors），供上层挑「最小可用单机规格」
- 查询可用区（list_available_zones，备用）
- 创建实例（按需 postPaid / 单机 / 最小规格）
- 轮询实例状态直到 RUNNING（有界退避，不死循环）
- 读取内网访问端点（ip / port）
- 检查/补齐安全组规则（ECS 内网段访问 6379），VPC SDK 缺失时打印手工指引

依赖官方 SDK：huaweicloudsdkdcs / huaweicloudsdkcore（安全组可选 huaweicloudsdkvpc）
安装：pip install -r requirements.txt
"""
from __future__ import annotations

import re
import time

from dcs_common import DEFAULT_PORT, backoff_delays

# available_zones 里混有内部资源 ID（32 位 hex），实际可用区形如 cn-east-3a
_AZ_CODE_RE = re.compile(r"^[a-z][a-z0-9-]*-\d+[a-z]$")

try:  # 允许在未安装 SDK 的环境（纯逻辑单测）下 import 本模块
    from huaweicloudsdkcore.auth.credentials import BasicCredentials
    from huaweicloudsdkdcs.v2 import DcsClient
    from huaweicloudsdkdcs.v2.region.dcs_region import DcsRegion
    from huaweicloudsdkdcs.v2 import (
        CreateInstanceRequest,
        CreateInstanceBody,
        BssParam,
        ListInstancesRequest,
        ListFlavorsRequest,
        ListAvailableZonesRequest,
        ShowInstanceRequest,
        DeleteSingleInstanceRequest,
    )

    SDK_AVAILABLE = True
    _SDK_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - 仅在缺依赖时命中
    SDK_AVAILABLE = False
    _SDK_IMPORT_ERROR = _exc


RUNNING_STATES = {"RUNNING"}
FAILED_STATES = {
    "CREATEFAILED",
    "CREATE_FAILED",
    "CREATINGFAILED",
    "ERROR",
    "FROZEN",
    "DELETED",
    "DELETE_FAILED",
    "RESTARTFAILED",
    "RESTART_FAILED",
}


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


def _dedupe(seq):
    seen = set()
    out = []
    for x in seq:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def extract_endpoint(instance):
    """从实例对象提取 (private_ip, port)。"""
    ip = _field(instance, "ip", "private_ip", "private_ips")
    if isinstance(ip, (list, tuple)):
        ip = ip[0] if ip else None
    port = _field(instance, "port", default=DEFAULT_PORT)
    return ip, int(port) if port else DEFAULT_PORT


def _rule_matches(rule, cidr, port):
    """判断一条安全组规则是否已放行 cidr 访问给定端口（用于幂等）。"""
    direction = str(_field(rule, "direction", default="")).lower()
    protocol = str(_field(rule, "protocol", default="")).lower()
    remote = _field(rule, "remote_ip_prefix", "remote_group_id", default=None)
    pmin = _field(rule, "port_range_min", default=None)
    pmax = _field(rule, "port_range_max", default=None)
    if direction not in ("ingress", ""):
        return False
    if protocol not in ("tcp", ""):
        return False
    if remote != cidr:
        return False
    try:
        pmin_i = int(pmin) if pmin is not None else None
        pmax_i = int(pmax) if pmax is not None else None
    except (TypeError, ValueError):
        pmin_i, pmax_i = None, None
    if pmin_i is None and pmax_i is None:
        return True  # 全端口放行也覆盖
    lo = pmin_i if pmin_i is not None else -1
    hi = pmax_i if pmax_i is not None else 65535
    return lo <= int(port) <= hi


class DcsProvisioner:
    """华为云 DCS v2 操作封装。"""

    def __init__(self, ak, sk, region, project_id=None, log=print):
        if not SDK_AVAILABLE:
            raise RuntimeError(
                "未安装华为云 DCS SDK，请先执行：pip install -r requirements.txt\n原始错误：%r"
                % (_SDK_IMPORT_ERROR,)
            )
        self.region = region
        self.log = log
        self._ak = ak
        self._sk = sk
        self._project_id = project_id
        credentials = BasicCredentials(ak, sk)
        if project_id:
            credentials.project_id = project_id
        self.client = (
            DcsClient.new_builder()
            .with_credentials(credentials)
            .with_region(DcsRegion.value_of(region))
            .build()
        )

    # ---------- 查询 ----------
    def find_instance_by_name(self, name):
        """按实例名精确查找；存在则返回实例对象，否则 None（幂等的「先查」）。"""
        request = ListInstancesRequest(name=name, name_equal=True, limit=100)
        response = self.client.list_instances(request)
        for inst in _field(response, "instances", default=[]) or []:
            if getattr(inst, "name", None) == name:
                return inst
        return None

    def get_instance(self, instance_id):
        """按实例 ID 查详情（ShowInstanceResponse）。"""
        response = self.client.show_instance(ShowInstanceRequest(instance_id=instance_id))
        return response

    def list_flavors(self, engine="Redis", engine_version="5.0", instance_type="single"):
        """查询可售规格，转成轻量 dict 列表供 select_smallest_flavor 使用。

        每项：{spec_code, capacity, cache_mode, engine, engine_version, az_codes}
        az_codes 为空表示该规格当前无可用区库存（不可售）。
        """
        request = ListFlavorsRequest(
            engine=engine, engine_version=engine_version, cache_mode=instance_type
        )
        response = self.client.list_flavors(request)
        items = _field(response, "flavors", default=[]) or []
        result = []
        for it in items:
            az_codes = []
            faz = _field(it, "flavors_available_zones", default=[]) or []
            for az in faz:
                for code in _field(az, "az_codes", default=[]) or []:
                    if isinstance(code, str) and _AZ_CODE_RE.match(code):
                        az_codes.append(code)
                for z in _field(az, "available_zones", default=[]) or []:
                    zc = z if isinstance(z, str) else _field(z, "code", "id")
                    if isinstance(zc, str) and _AZ_CODE_RE.match(zc):
                        az_codes.append(zc)
            raw_cap = _field(it, "capacity", default=None)
            if isinstance(raw_cap, (list, tuple)):
                vals = []
                for c in raw_cap:
                    try:
                        vals.append(float(c))
                    except (TypeError, ValueError):
                        pass
                cap = min(vals) if vals else None
            else:
                try:
                    cap = float(raw_cap)
                except (TypeError, ValueError):
                    cap = None
            result.append(
                {
                    "spec_code": _field(it, "spec_code"),
                    "capacity": cap,
                    "cache_mode": _field(it, "cache_mode"),
                    "engine": _field(it, "engine"),
                    "engine_version": _field(it, "engine_version"),
                    "az_codes": _dedupe(az_codes),
                }
            )
        return result

    def list_available_zones(self):
        """查询可用区（备用 / 排错用）。"""
        response = self.client.list_available_zones(ListAvailableZonesRequest())
        zones = _field(response, "available_zones", default=[]) or []
        return [
            {
                "code": _field(z, "code"),
                "name": _field(z, "name"),
                "id": _field(z, "id"),
                "port": _field(z, "port"),
                "availability": _field(z, "resource_availability"),
            }
            for z in zones
        ]

    # ---------- 创建 ----------
    def create_instance(
        self,
        name,
        engine,
        engine_version,
        capacity,
        spec_code,
        az_codes,
        vpc_id,
        subnet_id,
        security_group_id,
        password,
        port=DEFAULT_PORT,
    ):
        """创建按需(postPaid) DCS Redis 单实例，返回 instance_id。"""
        body = CreateInstanceBody(
            name=name,
            engine=engine,
            engine_version=engine_version,
            capacity=float(capacity),
            spec_code=spec_code,
            az_codes=list(az_codes),
            vpc_id=vpc_id,
            subnet_id=subnet_id,
            security_group_id=security_group_id,
            password=password,
            port=int(port),
            no_password_access=False,
            bss_param=BssParam(charging_mode="postPaid"),  # 硬性约束：按需
        )
        response = self.client.create_instance(CreateInstanceRequest(body=body))
        insts = _field(response, "instances", default=[]) or []
        if insts:
            instance_id = _field(insts[0], "instance_id", "id")
            if instance_id:
                return instance_id
        # 兜底：部分版本把 id 放在顶层
        return _field(response, "instance_id", "id")

    # ---------- 轮询 ----------
    def wait_until_running(self, instance_id, timeout_seconds=900, max_attempts=40):
        """有界轮询实例状态直到 RUNNING。超时/失败即抛错，绝不无限等待。"""
        delays = backoff_delays(initial=10, factor=2, max_delay=60, max_attempts=max_attempts)
        started = time.time()
        last_status = "UNKNOWN"
        for attempt, delay in enumerate(delays, start=1):
            inst = self.get_instance(instance_id)
            last_status = str(_field(inst, "status", default="UNKNOWN"))
            self.log(
                "  第 %d/%d 次探测：实例状态 = %s（已等待 %ds）"
                % (attempt, len(delays), last_status, int(time.time() - started))
            )
            if last_status in RUNNING_STATES:
                return inst
            if last_status in FAILED_STATES:
                raise RuntimeError("实例进入异常状态 %s，请到控制台排查" % last_status)
            if time.time() - started > timeout_seconds:
                raise TimeoutError(
                    "等待实例 RUNNING 超时（> %ds，最后状态 %s）" % (timeout_seconds, last_status)
                )
            if attempt < len(delays):
                time.sleep(delay)
        raise TimeoutError("达到最大轮询次数仍未 RUNNING（最后状态 %s）" % last_status)

    def delete_instance(self, instance_id):
        """删除实例（演示完毕后释放，避免持续计费）。"""
        return self.client.delete_single_instance(
            DeleteSingleInstanceRequest(instance_id=instance_id)
        )

    # ---------- 安全组 ----------
    def ensure_security_group_rule(self, sg_id, cidr, port=DEFAULT_PORT):
        """确保安全组放行 cidr -> TCP:port（幂等）。

        VPC SDK 未安装或接口不可用时，打印明确的人工指引而不中断主流程。
        安全组禁止放行 0.0.0.0/0（在上层 validate_client_cidr 已拦截）。
        """
        try:
            import huaweicloudsdkvpc.v2 as vpc
            from huaweicloudsdkvpc.v2.region.vpc_region import VpcRegion
        except Exception as exc:
            self.log("  ! 未安装 huaweicloudsdkvpc（%r），无法自动补安全组规则" % (exc,))
            self._print_sg_manual_guide(sg_id, cidr, port)
            return False
        try:
            vcred = BasicCredentials(self._ak, self._sk)
            if self._project_id:
                vcred.project_id = self._project_id
            vclient = (
                vpc.VpcClient.new_builder()
                .with_credentials(vcred)
                .with_region(VpcRegion.value_of(self.region))
                .build()
            )
            # 查询已有规则，做幂等判断
            try:
                resp = vclient.list_security_group_rules(
                    vpc.ListSecurityGroupRulesRequest(security_group_id=sg_id, limit=100)
                )
                for rule in _field(resp, "security_group_rules", default=[]) or []:
                    if _rule_matches(rule, cidr, port):
                        self.log(
                            "  = 安全组 %s 已存在放行 %s -> TCP:%s 的规则，跳过"
                            % (sg_id, cidr, port)
                        )
                        return True
            except Exception as exc:
                self.log("  ! 查询安全组规则失败（继续尝试创建）：%s" % exc_detail(exc))

            opt_cls = getattr(vpc, "CreateSecurityGroupRuleOption", None)
            req_cls = getattr(vpc, "CreateSecurityGroupRuleRequest", None)
            if opt_cls is None or req_cls is None:
                self.log("  ! 当前 VPC SDK 无安全组规则创建接口")
                self._print_sg_manual_guide(sg_id, cidr, port)
                return False
            body = opt_cls(
                security_group_id=sg_id,
                direction="ingress",
                ethertype="IPv4",
                protocol="tcp",
                port_range_min=int(port),
                port_range_max=int(port),
                remote_ip_prefix=cidr,
                description="dcs-redis-provision allow %s" % cidr,
            )
            vclient.create_security_group_rule(req_cls(body=body))
            self.log("  + 已为安全组 %s 添加放行 %s -> TCP:%s" % (sg_id, cidr, port))
            return True
        except Exception as exc:
            self.log("  ! 自动补安全组规则失败：%s" % exc_detail(exc))
            self._print_sg_manual_guide(sg_id, cidr, port)
            return False

    def _print_sg_manual_guide(self, sg_id, cidr, port):
        self.log(
            "  → 请在控制台「VPC > 安全组 > %s > 入方向规则」添加：协议 TCP，"
            "端口 %s，源地址 %s。\n"
            "     或执行：hcloud VPC CreateSecurityGroupRule --security_group_id=%s "
            "--direction=ingress --protocol=tcp --port_range_min=%s --port_range_max=%s "
            "--remote_ip_prefix=%s"
            % (sg_id, port, cidr, sg_id, port, port, cidr)
        )