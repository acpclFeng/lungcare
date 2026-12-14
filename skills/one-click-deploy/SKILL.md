---
name: one-click-deploy
description: |
  Deploy the lungcare FastAPI service from this workspace to the existing Huawei Cloud ECS
  (root@115.175.72.194, /opt/lungcare, systemd unit "lungcare", port 8098), restart it,
  run the health check, and write deploy/timings.json with per-step seconds.
  Use when the user asks to deploy / redeploy / 一键部署 / 部署上线 / 发布 the project to ECS,
  or to produce evidence that deployment was done through a CodeArts Skill.
---

# one-click-deploy — 肺影随访 一键部署

## 什么时候用
用户说「部署 / 重新部署 / 一键部署 / 部署上线 / 发布到 ECS」时使用本技能。

## 目标环境（固定）
- ECS：`root@115.175.72.194`，Ubuntu 24.04，Python 3.12
- 目录：`/opt/lungcare`
- 服务：systemd 单元 `lungcare`，端口 `8098`
- 健康检查：`GET http://127.0.0.1:8098/api/healthz` 应返回 `{"ok": true, ...}`

## 执行步骤（在工作区根目录执行）
1. 先确认 SSH 可用：`ssh -o BatchMode=yes -o ConnectTimeout=8 root@115.175.72.194 "echo SSH_OK"`。
   若提示需要密码或失败，停下来把原样报错告诉用户，不要改用手工 scp。
2. 运行部署 + 计时脚本：
   ```
   powershell -ExecutionPolicy Bypass -File deploy\deploy_with_timing.ps1 -Server 115.175.72.194
   ```
   脚本会：同步 api/web/tests/model/deploy/tools、同步 data/cases、同步 requirements.txt/README.md、
   `systemctl restart lungcare`、健康检查，并把各阶段耗时写入 `deploy\timings.json`。
3. 把 `deploy\timings.json` 的内容原样展示给用户（包含 steps 与 total_seconds）。
4. 把 `healthz` 的原始 JSON 与 `systemctl is-active lungcare` 的输出一并展示。

## 硬性约束
- 不改 `api/`、`web/` 下任何代码（部署环节只搬运）。
- **绝不覆盖** `/opt/lungcare/data/app.db`（线上随访数据）与 `/opt/lungcare/.env`。
- 不开放新端口，只用 8098；不动安全组。
- 任一命令退出码非 0 立即停止并原样输出报错。
