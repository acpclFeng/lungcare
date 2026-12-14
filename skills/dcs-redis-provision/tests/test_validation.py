# -*- coding: utf-8 -*-
"""dcs_common.py 纯逻辑单元测试（离线，不依赖华为云 SDK）。"""
import pytest

from dcs_common import (
    ValidationError,
    backoff_delays,
    build_redis_url,
    build_release_hint,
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

pytestmark = pytest.mark.unit


class TestInstanceName:
    def test_valid(self):
        assert validate_instance_name("lungcare-redis") == "lungcare-redis"
        assert validate_instance_name("redis_1") == "redis_1"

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


class TestEngine:
    def test_valid(self):
        assert validate_engine("Redis") == "Redis"
        assert validate_engine("redis") == "Redis"
        assert validate_engine("Memcached") == "Memcached"

    @pytest.mark.parametrize("bad", ["", "MongoDB", "mysql"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_engine(bad)


class TestEngineVersion:
    def test_valid(self):
        assert validate_engine_version("5.0") == "5.0"
        assert validate_engine_version("6.0") == "6.0"

    @pytest.mark.parametrize("bad", ["", "5", "v5.0", "five"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_engine_version(bad)


class TestCapacity:
    def test_valid(self):
        assert validate_capacity(0.125) == 0.125
        assert validate_capacity("0.5") == 0.5
        assert validate_capacity(1) == 1.0

    def test_none(self):
        assert validate_capacity(None) is None

    @pytest.mark.parametrize("bad", [0, -1, 2000, "abc"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_capacity(bad)


class TestInstanceType:
    def test_valid(self):
        assert validate_instance_type("single") == "single"
        assert validate_instance_type("HA") == "ha"

    @pytest.mark.parametrize("bad", ["", "primary", "solo"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_instance_type(bad)


class TestPassword:
    def test_valid(self):
        assert validate_password("Str0ng#Pass1") == "Str0ng#Pass1"
        assert validate_password("Abcdef12")  # 大写+小写+数字 = 3 类

    @pytest.mark.parametrize(
        "bad", ["", "short1A", "alllowercase", "12345678", "Abcdefgh", "Ab1", "A" * 65]
    )
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_password(bad)


class TestClientCidr:
    def test_valid(self):
        assert validate_client_cidr("192.168.0.0/24") == "192.168.0.0/24"
        assert validate_client_cidr("10.0.0.5/32") == "10.0.0.5/32"

    @pytest.mark.parametrize("bad", ["", "0.0.0.0/0", "::/0", "not-a-cidr", "999.1.1.1/24"])
    def test_invalid(self, bad):
        with pytest.raises(ValidationError):
            validate_client_cidr(bad)


class TestSelectSmallestFlavor:
    def _flavors(self):
        return [
            {"spec_code": "redis.single.0.5", "capacity": 0.5, "cache_mode": "single", "az_codes": ["az1"]},
            {"spec_code": "redis.single.0.125", "capacity": 0.125, "cache_mode": "single", "az_codes": ["az1"]},
            {"spec_code": "redis.single.0.125.nostock", "capacity": 0.125, "cache_mode": "single", "az_codes": []},
            {"spec_code": "redis.ha.1", "capacity": 1, "cache_mode": "ha", "az_codes": ["az1"]},
        ]

    def test_picks_smallest_available_single(self):
        chosen = select_smallest_flavor(self._flavors(), "single")
        assert chosen["spec_code"] == "redis.single.0.125"

    def test_skips_out_of_stock(self):
        # 无库存的 0.125 不能入选
        chosen = select_smallest_flavor(self._flavors(), "single")
        assert chosen["az_codes"] == ["az1"]

    def test_desired_capacity_preferred(self):
        chosen = select_smallest_flavor(self._flavors(), "single", desired_capacity=0.5)
        assert chosen["spec_code"] == "redis.single.0.5"

    def test_filters_by_type(self):
        chosen = select_smallest_flavor(self._flavors(), "ha")
        assert chosen["spec_code"] == "redis.ha.1"

    def test_master_standby_normalized_as_ha(self):
        flavors = [{"spec_code": "x", "capacity": 2, "cache_mode": "master_standby", "az_codes": ["az1"]}]
        assert select_smallest_flavor(flavors, "ha")["spec_code"] == "x"

    def test_none_when_no_stock(self):
        flavors = [{"spec_code": "x", "capacity": 0.125, "cache_mode": "single", "az_codes": []}]
        assert select_smallest_flavor(flavors, "single") is None


class TestRedisUrl:
    def test_url_encoding(self):
        url = build_redis_url("p@ss:w/rd#1", "10.0.0.1")
        assert url == "redis://:p%40ss%3Aw%2Frd%231@10.0.0.1:6379/0"

    def test_default_port_and_db(self):
        assert build_redis_url("p", "h").endswith("@h:6379/0")

    def test_template_has_placeholder_not_secret(self):
        tpl = render_url_template("10.0.0.1")
        assert tpl == "redis://:<password>@10.0.0.1:6379/0"

    def test_mask_hides_password(self):
        url = build_redis_url("SuperSecret1", "10.0.0.1")
        masked = mask_redis_url(url)
        assert "SuperSecret1" not in masked
        assert masked == "redis://:******@10.0.0.1:6379/0"


class TestBackoff:
    def test_capped_sequence(self):
        assert backoff_delays(initial=10, factor=2, max_delay=60, max_attempts=5) == [10, 20, 40, 60, 60]

    def test_zero_attempts(self):
        assert backoff_delays(max_attempts=0) == []


class TestEnvFile:
    def test_upsert_idempotent_and_no_password(self, tmp_path):
        p = tmp_path / "lungcare.env"
        p.write_text("OTHER=1\nDCS_INSTANCE_ID=old\n", encoding="utf-8")
        block = render_env_block(
            {
                "instance_id": "i-1",
                "private_ip": "192.168.0.5",
                "port": 6379,
                "billing": "postPaid",
                "url_template": "redis://:<password>@192.168.0.5:6379/0",
            }
        )
        kv = {}
        for line in block.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                kv[k] = v
        upsert_env_file(p, kv)
        text1 = p.read_text(encoding="utf-8")
        assert "OTHER=1" in text1
        assert "DCS_INSTANCE_ID=i-1" in text1
        assert "old" not in text1
        assert "DCS_REDIS_URL_TEMPLATE=redis://:<password>@192.168.0.5:6379/0" in text1

        upsert_env_file(p, kv)
        text2 = p.read_text(encoding="utf-8")
        assert text2 == text1  # 幂等


class TestSummary:
    def test_masks_password_and_has_release(self):
        from dcs_common import format_summary

        info = {
            "instance_name": "lungcare-redis",
            "instance_id": "abc-123",
            "region": "cn-east-3",
            "private_ip": "192.168.0.162",
            "port": 6379,
            "billing": "postPaid",
            "instance_type": "single",
            "spec_code": "redis.single.xu1.tiny.0.125",
            "capacity_gb": 0.125,
            "redis_url": build_redis_url("SuperSecret1", "192.168.0.162"),
        }
        text = format_summary(info)
        assert "释放命令" in text
        assert "PING" in text
        assert "SuperSecret1" not in text
        assert "redis://:******@192.168.0.162:6379/0" in text

    def test_release_hint_contains_delete(self):
        hint = build_release_hint("abc-123", "cn-east-3", "lungcare-redis")
        assert "DeleteSingleInstance" in hint
        assert "abc-123" in hint