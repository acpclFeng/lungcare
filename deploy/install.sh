#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# 肺影随访 · 华为云 ECS 一键部署脚本
#
#   用法（在仓库根目录执行）：
#       sudo bash deploy/install.sh
#
#   做四件事：
#     1. 检查 Python 版本（numpy 2.5 需要 >= 3.11；Ubuntu 22.04 自带的 3.10 不够）
#     2. 把仓库安装到 /opt/lungcare，建独立用户 lungcare 和 venv
#     3. 装依赖、生成 .env（不存在才生成，不覆盖你的密钥）
#     4. 注册 systemd 服务，开机自启 + 崩溃自动重启，最后做一次健康检查
#
#   幂等：重复执行只更新代码和依赖，不会冲掉 .env 和数据库。
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/lungcare}"
APP_USER="${APP_USER:-lungcare}"
APP_PORT="${APP_PORT:-8098}"
SERVICE="${SERVICE:-lungcare}"

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

info() { printf '\033[1;36m[install]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[fail]\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "请用 root 执行：sudo bash deploy/install.sh"

# ── 1. Python 版本 ──────────────────────────────────────────────────────────
info "检查 Python 版本（需要 >= 3.11，numpy 2.5 没有 cp310 wheel）"
PY=""
for cand in python3.13 python3.12 python3.11 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
        ver="$("$cand" -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
        if "$cand" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,11) else 1)'; then
            PY="$cand"; info "使用 $cand（$ver）"; break
        fi
    fi
done

if [[ -z "$PY" ]]; then
    warn "系统 Python 低于 3.11，尝试用 deadsnakes 安装 python3.12"
    apt-get update -y
    apt-get install -y --no-install-recommends software-properties-common
    add-apt-repository -y ppa:deadsnakes/ppa
    apt-get update -y
    apt-get install -y --no-install-recommends python3.12 python3.12-venv python3.12-dev
    PY=python3.12
fi

info "安装系统依赖"
# 先刷新索引：镜像站的补丁版本会滚动，索引过期会报 404（python3.12-venv 常见）
apt-get update -y >/dev/null 2>&1 || warn "apt-get update 失败，继续尝试安装"
apt-get install -y --no-install-recommends "${PY}-venv" ca-certificates curl >/dev/null 2>&1 \
    || apt-get install -y --no-install-recommends python3-venv ca-certificates curl

# ── 2. 用户与目录 ───────────────────────────────────────────────────────────
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    info "创建系统用户 $APP_USER"
    useradd --system --create-home --shell /usr/sbin/nologin "$APP_USER"
fi

info "同步代码到 $APP_DIR"
mkdir -p "$APP_DIR"
if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
    command -v rsync >/dev/null 2>&1 || apt-get install -y --no-install-recommends rsync
    rsync -a --delete \
        --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
        --exclude 'data/app.db' --exclude '.env' \
        "$SRC_DIR"/ "$APP_DIR"/
fi

# ── 3. venv 与依赖 ──────────────────────────────────────────────────────────
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    info "创建虚拟环境"
    "$PY" -m venv "$APP_DIR/.venv"
fi

info "安装 Python 依赖"
# 默认走华为云镜像：海外 pypi 在国内 ECS 上经常 read timeout
PIP_INDEX="${PIP_INDEX:-https://repo.huaweicloud.com/repository/pypi/simple}"
PIP_HOST="${PIP_INDEX#https://}"; PIP_HOST="${PIP_HOST%%/*}"
info "pip 源：$PIP_INDEX"
PIP_OPTS=(--timeout 120 --retries 5 -i "$PIP_INDEX" --trusted-host "$PIP_HOST")
"$APP_DIR/.venv/bin/pip" install --upgrade pip -q "${PIP_OPTS[@]}"
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt" "${PIP_OPTS[@]}"

# ── 4. 环境变量与数据目录 ───────────────────────────────────────────────────
mkdir -p "$APP_DIR/data/uploads"
mkdir -p "$APP_DIR/data/cases"

if [[ ! -f "$APP_DIR/.env" ]]; then
    info "生成 $APP_DIR/.env（从 .env.example 复制，请按需填写云服务连接串）"
    cp "$APP_DIR/.env.example" "$APP_DIR/.env"
    warn "现在用的是 sqlite + 模板报告；填好 DATABASE_URL / LLM_* 后重启服务即可切到 RDS + 盘古"
fi
chmod 600 "$APP_DIR/.env"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# ── 5. systemd ──────────────────────────────────────────────────────────────
info "注册 systemd 服务 $SERVICE"
install -m 644 "$APP_DIR/deploy/${SERVICE}.service" "/etc/systemd/system/${SERVICE}.service"

# 端口和路径可能被环境变量覆盖，这里同步进 unit
sed -i "s|/opt/lungcare|$APP_DIR|g" "/etc/systemd/system/${SERVICE}.service"
sed -i "s|--port 8098|--port $APP_PORT|g" "/etc/systemd/system/${SERVICE}.service"
sed -i "s|^User=.*|User=$APP_USER|g" "/etc/systemd/system/${SERVICE}.service"

systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null
systemctl restart "$SERVICE"

# ── 6. 健康检查 ─────────────────────────────────────────────────────────────
info "等待服务起来…"
ok=0
for i in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${APP_PORT}/api/healthz" >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
done

if [[ $ok -eq 1 ]]; then
    info "健康检查通过："
    curl -fsS "http://127.0.0.1:${APP_PORT}/api/healthz"; echo
    info "公网访问：http://<你的弹性公网IP>:${APP_PORT}/  （安全组记得放行 ${APP_PORT}）"
else
    die "服务没起来，看日志：journalctl -u ${SERVICE} -n 50 --no-pager"
fi

cat <<EOF

下一步（可选）：
  · 看日志      journalctl -u ${SERVICE} -f
  · 改配置      sudo nano ${APP_DIR}/.env  然后  sudo systemctl restart ${SERVICE}
  · 接 RDS      把 DATABASE_URL=mysql://user:pass@内网IP:3306/lungcare 写进 .env
  · 接盘古      LLM_PROVIDER=pangu + LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
EOF
