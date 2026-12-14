# -*- coding: utf-8 -*-
"""rds_common.py 纯逻辑单元测试（离线，不依赖华为云 SDK）。"""
import pytest

from rds_common import (
    ValidationError,
    backoff_delays,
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

pytestmark = pytest.mark.unit


class TestInstanceName:
    def test_valid(self):
        assert validate_instance_name("rds-6525") == "rds-6525"
        assert validate_instance_name("lungcare") == "lungcare"

    @pytest.mark.parametrize("bad", ["", "ab", "-abc", "1abc", "abc-", "a b", "a" * 65, "实例"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_instance_name(bad)


class TestRegion:
    def test_valid(self):
        assert validate_region("cn-east-3") == "cn-east-3"

    @pytest.mark.parametrize("bad", ["", "cn", "CN-EAST-3", "cneast3", "cn-east"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_region(bad)


class TestSpec:
    def test_valid(self):
        assert validate_spec("rds.mysql.x1.large.2") == "rds.mysql.x1.large.2"

    @pytest.mark.parametrize(
        "bad", ["", "rds.mysql.x1.large", "mysql.x1.large.2", "rds.mysql.X1.large.2"]
    )
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_spec(bad)


class TestStorage:
    def test_valid(self):
        assert validate_storage_gb(40) == 40
        assert validate_storage_gb("100") == 100

    @pytest.mark.parametrize("bad", [30, 45, 4010, "abc", None])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_storage_gb(bad)


class TestDbName:
    def test_valid(self):
        assert validate_db_name("lungcare") == "lungcare"

    @pytest.mark.parametrize("bad", ["", "1db", "mysql", "sys", "a" * 65, "db-name"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_db_name(bad)


class TestDbUser:
    def test_valid(self):
        assert validate_db_user("lungcare") == "lungcare"

    @pytest.mark.parametrize("bad", ["", "root", "1user", "a" * 33, "us er"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_db_user(bad)


class TestPassword:
    def test_valid(self):
        assert validate_password("StrongPwd#123") == "StrongPwd#123"
        assert validate_password("Abcdef12")  # 大写+小写+数字 = 3 类

    @pytest.mark.parametrize(
        "bad", ["", "short1A", "alllowercase", "12345678", "Abcdefgh", "Ab1", "A" * 33]
    )
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_password(bad)


class TestWhitelist:
    def test_valid(self):
        assert validate_whitelist_cidr("192.168.0.0/24") == "192.168.0.0/24"
        assert validate_whitelist_cidr("10.0.0.5/32") == "10.0.0.5/32"

    @pytest.mark.parametrize("bad", ["", "0.0.0.0/0", "::/0", "not-a-cidr", "999.1.1.1/24"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_whitelist_cidr(bad)


class TestDsn:
    def test_url_encoding(self):
        dsn = build_dsn("lungcare", "p@ss:w/rd#1", "10.0.0.1", 3306, "lungcare")
        assert dsn == (
            "mysql+pymysql://lungcare:p%40ss%3Aw%2Frd%231@10.0.0.1:3306/lungcare?charset=utf8mb4"
        )

    def test_default_port(self):
        assert ":3306/" in build_dsn("u", "p", "h", None, "d")


class TestBackoff:
    def test_capped_sequence(self):
        assert backoff_delays(initial=10, factor=2, max_delay=60, max_attempts=5) == [10, 20, 40, 60, 60]

    def test_zero_attempts(self):
        assert backoff_delays(max_attempts=0) == []


class TestEnvFile:
    def test_upsert_idempotent(self, tmp_path):
        p = tmp_path / "lungcare.env"
        p.write_text("OTHER=1\nDATABASE_URL=old\n", encoding="utf-8")

        upsert_env_file(p, {"DATABASE_URL": "new", "RDS_INSTANCE_ID": "i-1"})
        text1 = p.read_text(encoding="utf-8")
        assert "OTHER=1" in text1
        assert "DATABASE_URL=new" in text1
        assert "RDS_INSTANCE_ID=i-1" in text1
        assert "old" not in text1

        upsert_env_file(p, {"DATABASE_URL": "new", "RDS_INSTANCE_ID": "i-1"})
        text2 = p.read_text(encoding="utf-8")
        assert text2 == text1  # 重复执行结果一致（幂等）


class TestSummary:
    def test_contains_release_and_dsn(self):
        info = {
            "instance_name": "rds-6525",
            "instance_id": "abc-123",
            "region": "cn-east-3",
            "private_ip": "192.168.0.162",
            "port": 3306,
            "billing": "postPaid",
            "spec": "rds.mysql.x1.large.2",
            "storage_gb": 40,
            "db_name": "lungcare",
            "db_user": "lungcare",
            "dsn": "mysql+pymysql://lungcare:p@192.168.0.162:3306/lungcare?charset=utf8mb4",
            "env_file": "~/lungcare.env",
        }
        text = format_summary(info)
        assert "释放命令" in text
        assert info["dsn"] in text
        assert "postPaid" in text

    def test_render_env_block_has_database_url(self):
        block = render_env_block({"dsn": "mysql+pymysql://x", "instance_id": "id1"})
        assert "DATABASE_URL=mysql+pymysql://x" in block
        assert "RDS_INSTANCE_ID=id1" in block