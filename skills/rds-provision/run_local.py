"""本地运行 rds-provision 的入口：交互式读凭据，不写进命令行历史 / 文件。

用法（在仓库根目录）：
    python .codeartsdoer\\skills\\rds-provision\\run_local.py
    python .codeartsdoer\\skills\\rds-provision\\run_local.py --dry-run
    python .codeartsdoer\\skills\\rds-provision\\run_local.py --instance-name rds-6525 --region cn-east-3 --whitelist-cidr 192.168.0.0/24

说明：
- AK/SK/库密码用 getpass 读，不回显；
- 默认参数：复用 rds-6525（华东-上海一），库 lungcare、账号 lungcare、白名单 192.168.0.0/24；
- 若已在环境变量里设了 HUAWEICLOUD_SDK_AK / HUAWEICLOUD_SDK_SK / RDS_DB_PASSWORD 则直接使用。
"""
import getpass
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "scripts" / "provision_rds.py"

DEFAULT_ARGS = [
    "--instance-name", "rds-6525",
    "--region", "cn-east-3",
    "--spec", "rds.mysql.x1.large.2",
    "--storage-gb", "40",
    "--db-name", "lungcare",
    "--db-user", "lungcare",
    "--whitelist-cidr", "192.168.0.0/24",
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
        os.environ.setdefault("RDS_DB_PASSWORD", "Abcd1234!")
    else:
        os.environ["HUAWEICLOUD_SDK_AK"] = need("HUAWEICLOUD_SDK_AK")
        os.environ["HUAWEICLOUD_SDK_SK"] = need("HUAWEICLOUD_SDK_SK")
        os.environ["RDS_DB_PASSWORD"] = need(
            "RDS_DB_PASSWORD", "RDS_DB_PASSWORD（lungcare 账号密码，8-32位含大小写数字）: ")

    if not any(a.startswith("--instance-name") for a in args):
        args = DEFAULT_ARGS + args
    if dry and "--private-ip" not in args:
        args = args + ["--private-ip", "192.168.0.162"]
    code = subprocess.call([sys.executable, str(SCRIPT)] + args)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
