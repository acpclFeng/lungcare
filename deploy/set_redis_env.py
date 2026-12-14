# -*- coding: utf-8 -*-
"""在 ECS 上把 Redis(DCS) 连接串写入 /opt/lungcare/.env，并重启服务。

用法（在 Windows PowerShell 里执行，会提示输入 Redis 密码）：
    ssh -t root@115.175.72.194 "python3 /opt/lungcare/deploy/set_redis_env.py"

密码用 getpass 读取：不回显、不落命令行历史、不进进程参数列表。
写进 .env 时口令做 URL 编码，'.env' 权限设为 600。
"""
from __future__ import annotations

import getpass
import os
import subprocess
import urllib.parse

ENV_PATH = "/opt/lungcare/.env"
HOST = os.getenv("REDIS_HOST", "192.168.0.28")
PORT = os.getenv("REDIS_PORT", "6379")
DB = os.getenv("REDIS_DB", "0")


def main() -> int:
    pwd = getpass.getpass("Redis(DCS) 访问密码（不显示）: ")
    if not pwd:
        print("没有输入密码，已取消。")
        return 1
    url = f"redis://:{urllib.parse.quote(pwd, safe='')}@{HOST}:{PORT}/{DB}"

    lines: list[str] = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as f:
            lines = [ln.rstrip("\n") for ln in f if not ln.startswith("REDIS_URL=")]
    lines.append(f"REDIS_URL={url}")
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(ENV_PATH, 0o600)
    print(f"REDIS_URL 已写入 {ENV_PATH}（指向 {HOST}:{PORT}/{DB}，口令已隐藏）")

    subprocess.run(["systemctl", "restart", "lungcare"], check=True)
    print("lungcare 服务已重启。接下来验证：curl -s http://127.0.0.1:8098/api/healthz")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
