# -*- coding: utf-8 -*-
"""dcs-redis-provision 主流程 E2E 测试（dry-run，离线，不触网）。"""
import pytest

import provision_dcs

pytestmark = pytest.mark.e2e

BASE_ARGS = [
    "--instance-name", "lungcare-redis",
    "--region", "cn-east-3",
    "--client-cidr", "192.168.0.0/24",
    "--password", "Str0ng#Pass1",
    "--private-ip", "192.168.0.162",
    "--port", "6379",
    "--dry-run",
]


def test_dry_run_writes_env_without_password(tmp_path, capsys):
    env_file = tmp_path / "lungcare.env"
    rc = provision_dcs.main(BASE_ARGS + ["--env-file", str(env_file)])
    assert rc == 0
    text = env_file.read_text(encoding="utf-8")
    # 非敏感元数据存在
    assert "DCS_PRIVATE_IP=192.168.0.162" in text
    assert "DCS_BILLING=postPaid" in text
    assert "DCS_PORT=6379" in text
    # 连接串是占位模板，绝不含明文密码
    assert "DCS_REDIS_URL_TEMPLATE=redis://:<password>@192.168.0.162:6379/0" in text
    assert "Str0ng#Pass1" not in text
    out = capsys.readouterr().out
    assert "创建摘要" in out
    assert "释放命令" in out
    assert "Str0ng#Pass1" not in out  # 日志不出现明文密码


def test_reject_broad_cidr(tmp_path):
    rc = provision_dcs.main(
        [
            "--instance-name", "lungcare-redis",
            "--region", "cn-east-3",
            "--client-cidr", "0.0.0.0/0",
            "--env-file", str(tmp_path / "x.env"),
            "--password", "Str0ng#Pass1",
            "--dry-run",
        ]
    )
    assert rc == 2


def test_rerun_is_idempotent(tmp_path):
    env_file = tmp_path / "lungcare.env"
    args = BASE_ARGS + ["--env-file", str(env_file)]
    assert provision_dcs.main(args) == 0
    first = env_file.read_text(encoding="utf-8")
    assert provision_dcs.main(args) == 0
    second = env_file.read_text(encoding="utf-8")
    assert first == second


def test_picks_capacity_override(tmp_path, capsys):
    env_file = tmp_path / "lungcare.env"
    rc = provision_dcs.main(BASE_ARGS + ["--env-file", str(env_file), "--capacity", "1"])
    assert rc == 0
    text = env_file.read_text(encoding="utf-8")
    assert "DCS_CAPACITY_GB=1" in text or "DCS_CAPACITY_GB=1.0" in text