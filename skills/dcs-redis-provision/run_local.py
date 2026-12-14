"""本地运行 dcs-redis-provision 的入口：交互式读凭据，不写进命令行历史 / 文件。

用法（在仓库根目录）：
    python skills\\dcs-redis-provision\\run_local.py
    python skills\\dcs-redis-provision\\run_local.py --dry-run
    python skills\\dcs-redis-provision\\run_local.py --vpc-id <vpc> --subnet-id <subnet> --security-group-id <sg>

说明：
- AK/SK/实例密码用 getpass 读取，不回显、不落盘；
- 默认参数：lungcare-redis（华东-上海一 cn-east-3），单机最小规格，放行 192.168.0.0/24；
- 若已在环境变量里设 HUAWEICLOUD_SDK_AK / HUAWEICLOUD_SDK_SK / DCS_REDIS_PASSWORD 则直接使用；
- 创建新实例须提供 --vpc-id / --subnet-id / --security-group-id（与 ECS 同一 VPC/子网）。
"""
import getpass
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "scripts" / "provision_dcs.py"

DEFAULT_ARGS = [
    "--instance-name", "lungcare-redis",
    "--region", "cn-east-3",
    "--engine", "Redis",
    "--engine-version", "5.0",
    "--instance-type", "single",
    "--client-cidr", "192.168.0.0/24",
    "--env-file", os.path.expanduser("~/lungcare.env"),
]


def need(name, prompt="", secret=True):
    v = os.getenv(name, "").strip()
    if v:
        return v
    v = getpass.getpass(prompt or f"{name}: ").strip()
    if not v:
        raise SystemExit(f"{name} 不能为空")
    return v


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    if dry:
        os.environ.setdefault("HUAWEICLOUD_SDK_AK", "dry-run")
        os.environ.setdefault("HUAWEICLOUD_SDK_SK", "dry-run")
        os.environ.setdefault("DCS_REDIS_PASSWORD", "DryRun#Placeholder1")
    else:
        os.environ["HUAWEICLOUD_SDK_AK"] = need("HUAWEICLOUD_SDK_AK")
        os.environ["HUAWEICLOUD_SDK_SK"] = need("HUAWEICLOUD_SDK_SK")
        os.environ["DCS_REDIS_PASSWORD"] = need(
            "DCS_REDIS_PASSWORD", "DCS_REDIS_PASSWORD（Redis 实例密码，8-64位含大小写数字特殊字符至少3类）: ")

    if not any(a.startswith("--instance-name") for a in args):
        args = DEFAULT_ARGS + args
    if dry and "--private-ip" not in args:
        args = args + ["--private-ip", "192.168.0.162"]
    code = subprocess.call([sys.executable, str(SCRIPT)] + args)
    raise SystemExit(code)


if __name__ == "__main__":
    main()