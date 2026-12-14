# 把本机仓库同步到 ECS 并重启服务（Windows PowerShell 版）
#
# 用法（在宿主机上执行，不是服务器上）：
#   .\deploy\sync.ps1
#   .\deploy\sync.ps1 -Server 115.175.72.194
#
# 首次执行会提示输入 root 密码（scp/ssh 各问一次是正常的）。
# 只同步代码与病例数据；**不会**动 data/app.db（线上随访记录），也不会动 .env。

param(
    [string]$Server   = "115.175.72.194",
    [string]$User     = "root",
    [string]$Remote   = "/opt/lungcare",
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
$target = "$User@$Server"

function Say($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

Say "目标：$target`:$Remote"
Say "源仓库：$RepoRoot"

# 1) 代码
foreach ($dir in @("api", "web", "tests", "model", "deploy", "tools")) {
    if (-not (Test-Path (Join-Path $RepoRoot $dir))) { Write-Host "跳过 $dir（不存在）"; continue }
    Say "同步 $dir/"
    & scp -r -q (Join-Path $RepoRoot $dir) "${target}:${Remote}/"
    if ($LASTEXITCODE -ne 0) { throw "同步 $dir 失败" }
}

# 2) 病例数据（必须覆盖：case3 换过病例）
Say "同步 data/cases/"
& ssh $target "mkdir -p $Remote/data/cases"
& scp -r -q (Join-Path $RepoRoot "data/cases/.") "${target}:${Remote}/data/cases/"
if ($LASTEXITCODE -ne 0) { throw "同步病例数据失败" }

# 3) 依赖清单与文档
foreach ($f in @("requirements.txt", "README.md")) {
    $p = Join-Path $RepoRoot $f
    if (Test-Path $p) { & scp -q $p "${target}:${Remote}/" }
}

# 4) 重启并体检
Say "重启服务并检查健康状态"
$probe = @'
set -e
if [ -f /opt/lungcare/deploy/install.sh ] && [ ! -d /opt/lungcare/venv ]; then
  echo "(首次部署) 运行 install.sh"; bash /opt/lungcare/deploy/install.sh || true
fi
systemctl restart lungcare
sleep 3
echo "--- healthz ---"
curl -s --max-time 8 http://127.0.0.1:8098/api/healthz
echo
echo "--- status ---"
systemctl is-active lungcare
echo "--- 病例数 ---"
curl -s --max-time 8 http://127.0.0.1:8098/api/cases | head -c 200
echo
'@
$probePath = Join-Path $env:TEMP "lungcare_probe.sh"
Set-Content -Path $probePath -Value ($probe -replace "`r`n", "`n") -Encoding ascii -NoNewline
& scp -q $probePath "${target}:/tmp/lungcare_probe.sh"
& ssh $target "bash /tmp/lungcare_probe.sh"
Remove-Item $probePath -ErrorAction SilentlyContinue

Say "完成。浏览器打开 http://$Server`:8098/ 确认顶部显示「服务正常 · 后端 onnx」"
