# -*- coding: utf-8 -*-
"""rds-provision 主流程 E2E 测试（dry-run，离线，不触网）。"""
import pytest

import provision_rds

pytestmark = pytest.mark.e2e

BASE_ARGS = [
    "--instance-name", "rds-6525",
    "--region", "cn-east-3",
    "--spec", "rds.mysql.x1.large.2",
    "--storage-gb", "40",
    "--db-name", "lungcare",
    "--db-user", "lungcare",
    "--whitelist-cidr", "192.168.0.0/24",
    "--db-password", "StrongPwd#123",
    "--private-ip", "192.168.0.162",
    "--port", "3306",
    "--dry-run",
]


def test_dry_run_writes_env(tmp_path, capsys):
    env_file = tmp_path / "lungcare.env"
    rc = provision_rds.main(BASE_ARGS + ["--env-file", str(env_file)])
    assert rc == 0
    text = env_file.read_text(encoding="utf-8")
    assert "DATABASE_URL=mysql+pymysql://lungcare:" in text
    assert "192.168.0.162:3306/lungcare" in text
    assert "RDS_BILLING=postPaid" in text
    out = capsys.readouterr().out
    assert "创建摘要" in out
    assert "释放命令" in out


def test_reject_broad_cidr(tmp_path):
    rc = provision_rds.main(
        [
            "--instance-name", "rds-6525",
            "--region", "cn-east-3",
            "--whitelist-cidr", "0.0.0.0/0",
            "--env-file", str(tmp_path / "x.env"),
            "--db-password", "StrongPwd#123",
            "--dry-run",
        ]
    )
    assert rc == 2


def test_rerun_is_idempotent(tmp_path):
    env_file = tmp_path / "lungcare.env"
    args = BASE_ARGS + ["--env-file", str(env_file)]
    assert provision_rds.main(args) == 0
    first = env_file.read_text(encoding="utf-8")
    assert provision_rds.main(args) == 0
    second = env_file.read_text(encoding="utf-8")
    assert first == second