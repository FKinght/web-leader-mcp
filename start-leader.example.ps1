#requires -Version 5.1
<#
.SYNOPSIS
  web-leader-mcp Windows 一键启动模板（HTTP MCP + 可选公网隧道）。

.DESCRIPTION
  复制本文件为 start-leader.ps1，修改下方“用户配置区”后运行：
      .\start-leader.ps1

  - 兼容 Windows PowerShell 5.1 与 PowerShell 7，文件编码为 UTF-8（无 BOM）。
  - 脚本只负责启动本机 HTTP MCP 服务（仅监听 127.0.0.1）和可选隧道，
    退出（Ctrl+C 或关闭窗口）时会一并清理本地服务进程。
  - 脚本绝不会打印 secret.txt 的明文内容，只在控制台提示密钥位置与连接器填写方式。

  提示：中文 Windows 自带的 PowerShell 5.1 在解析“无 BOM 的 UTF-8”脚本时，
  个别系统会把中文提示显示为乱码；可改用 PowerShell 7（pwsh）运行，
  或在确认脚本内容无误后另存为“UTF-8 带 BOM”。脚本语法同时兼容两者。
#>

# ============================ 用户配置区（请按需修改） ============================
# 允许本服务访问的工作区根目录白名单。
# 多个目录用分号 ; 分隔，例如 "D:\project-a;D:\project-b"。
# 严禁填写系统目录、用户主目录、整个磁盘根目录或本仓库目录本身。
$AllowedRoots = "D:\my-workspace"

# 是否开启写权限："0" = 只读（默认，强烈建议先只读跑通）；"1" = 允许 write 模式与 write_file。
$AllowWrite = "0"

# HTTP 鉴权模式："header"（默认推荐）/ "path"（兼容）/ "both"。
# 网页端连接器支持自定义请求头时务必使用 "header"（固定路径 /mcp + Authorization: Bearer <密钥> 或 X-WLM-Token 请求头）。
# 仅当网页端连接器只能填写单个 URL 时，才改为 "path"（URL 变为 /mcp/<密钥>）或 "both"。
$AuthMode = "header"

# 本地 HTTP MCP 监听端口（仅绑定 127.0.0.1）。
$Port = 47800

# 公网隧道模式："none" / "ngrok" / "cloudflared" / "tailscale"。
#   none        = 不启动隧道（仅本机调试）
#   ngrok       = ngrok http $Port --url=$NgrokDomain（推荐填免费静态域名）
#   cloudflared = cloudflared tunnel --url http://127.0.0.1:$Port
#   tailscale   = tailscale funnel $Port
$TunnelMode = "none"

# 仅 $TunnelMode = "ngrok" 时使用：ngrok 免费静态域名，例如 "your-domain.ngrok-free.dev"。
# 留空则退化为 ngrok 临时随机地址（每次重启都会变化，需要同步修改网页端连接器 URL）。
$NgrokDomain = ""
# ==================================================================================

$ErrorActionPreference = "Stop"

# 统一 UTF-8（无 BOM）输入输出编码
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = $utf8NoBom
try { [Console]::OutputEncoding = $utf8NoBom } catch { }

function Fail([string]$Message) {
    Write-Host ("[错误] " + $Message) -ForegroundColor Red
    exit 1
}

# ---------- 校验用户配置 ----------
if ([string]::IsNullOrWhiteSpace($AllowedRoots) -or $AllowedRoots.Trim() -eq 'D:\my-workspace') {
    Fail '请先编辑脚本顶部的 $AllowedRoots，填入你的专用工作区目录（不要填系统目录、用户主目录或整个磁盘根目录）。'
}
if ($AllowWrite -notin @("0", "1")) {
    Fail '$AllowWrite 只能是 "0"（只读，默认）或 "1"（允许写入）。'
}
if ($AuthMode -notin @("header", "path", "both")) {
    Fail '$AuthMode 只能是 "header"、"path" 或 "both"。'
}
if ($TunnelMode -notin @("none", "ngrok", "cloudflared", "tailscale")) {
    Fail '$TunnelMode 只能是 "none"、"ngrok"、"cloudflared" 或 "tailscale"。'
}
if ($Port -lt 1 -or $Port -gt 65535) {
    Fail '$Port 必须在 1..65535 之间。'
}

$rootList = @($AllowedRoots -split ';' | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" })
if ($rootList.Count -eq 0) {
    Fail '白名单目录为空。'
}
foreach ($root in $rootList) {
    if ($root -match '^[A-Za-z]:[\\/]?$' -or $root -eq '/' -or $root -eq '\') {
        Fail ('不允许把整个磁盘根目录加入白名单：' + $root)
    }
    if (-not (Test-Path -LiteralPath $root -PathType Container)) {
        Fail ('白名单目录不存在或不是目录：' + $root)
    }
}

# ---------- 检查虚拟环境与 server.py ----------
$repoDir = $PSScriptRoot
$pythonExe = Join-Path $repoDir ".venv\Scripts\python.exe"
$serverPy = Join-Path $repoDir "server.py"
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    Write-Host ("[错误] 找不到虚拟环境 Python：{0}" -f $pythonExe) -ForegroundColor Red
    Write-Host "请先在仓库目录执行："
    Write-Host "  python -m venv .venv"
    Write-Host "  .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
    exit 1
}
if (-not (Test-Path -LiteralPath $serverPy -PathType Leaf)) {
    Fail ("找不到 server.py：{0}" -f $serverPy)
}

# ---------- 检查隧道命令并组装参数 ----------
$tunnelProgram = $null
$tunnelArgs = @()
$publicHint = "http://127.0.0.1:$Port"
$publicNote = "本地地址（未启用隧道）"
if ($TunnelMode -ne "none") {
    $tunnelCmd = Get-Command $TunnelMode -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $tunnelCmd) {
        Write-Host ("[错误] 未找到隧道命令 {0}。请先安装并加入 PATH，或把 `$TunnelMode 改为 none 先用本地模式。" -f $TunnelMode) -ForegroundColor Red
        exit 1
    }
    $tunnelProgram = $tunnelCmd.Source
    $publicNote = "真实公网域名以隧道控制台输出为准"
    switch ($TunnelMode) {
        "ngrok" {
            if ([string]::IsNullOrWhiteSpace($NgrokDomain)) {
                Write-Host '[提示] $NgrokDomain 为空：将使用 ngrok 临时地址，每次重启都会变化，需要同步修改网页端连接器 URL；建议填写 ngrok 免费静态域名。' -ForegroundColor Yellow
                $tunnelArgs = @("http", "$Port")
            } else {
                $domain = $NgrokDomain.Trim()
                $tunnelArgs = @("http", "$Port", "--url=$domain")
                $publicHint = "https://$domain"
                $publicNote = "ngrok 静态域名"
            }
        }
        "cloudflared" {
            $tunnelArgs = @("tunnel", "--url", "http://127.0.0.1:$Port")
        }
        "tailscale" {
            $tunnelArgs = @("funnel", "$Port")
        }
    }
}

# ---------- 设置服务环境变量（仅当前进程及其子进程可见） ----------
$env:WLM_ALLOWED_ROOTS = ($rootList -join ';')
$env:WLM_ALLOW_WRITE = $AllowWrite
$env:WLM_AUTH_MODE = $AuthMode
$env:WLM_EXPOSE_LOCAL_PATHS = "0"

$secretPath = Join-Path $repoDir "secret.txt"

Write-Host ""
Write-Host "==================== web-leader-mcp 启动信息 ====================" -ForegroundColor Cyan
Write-Host ("本地服务监听 : http://127.0.0.1:{0}（仅回环地址）" -f $Port)
Write-Host ("白名单目录   : {0}" -f ($rootList -join ';'))
Write-Host ("写权限       : {0}（0=只读，1=允许写入）" -f $AllowWrite)
Write-Host ("鉴权模式     : {0}" -f $AuthMode)
Write-Host ("密钥位置     : {0}（若已设置环境变量 WLM_SECRET，则以该变量为准）" -f $secretPath)
Write-Host "安全提示     : 脚本不会打印密钥明文，请在本机自行打开 secret.txt 或查看环境变量 WLM_SECRET。"
Write-Host ("隧道模式     : {0}" -f $TunnelMode)
Write-Host ""
Write-Host "-------------------- 网页端 MCP 连接器填写方式 --------------------" -ForegroundColor Cyan
Write-Host ("公网地址基准 : {0}（{1}）" -f $publicHint, $publicNote)
Write-Host "[header 模式（默认，推荐）]"
Write-Host ("  连接器 URL  : {0}/mcp" -f $publicHint)
Write-Host "  自定义请求头: Authorization: Bearer <secret.txt 中的密钥>"
Write-Host "                或 X-WLM-Token: <secret.txt 中的密钥>"
Write-Host "[path 模式（仅当网页端连接器只能填单个 URL 时）]"
Write-Host ("  连接器 URL  : {0}/mcp/<secret.txt 中的密钥>" -f $publicHint)
Write-Host "-------------------------------------------------------------------"
Write-Host ""

# ---------- 启动本地 HTTP MCP 服务 ----------
Write-Host "[启动] 正在启动本地服务..."
$serverProc = Start-Process -FilePath $pythonExe `
    -ArgumentList @("server.py", "--transport", "http", "--host", "127.0.0.1", "--port", "$Port") `
    -WorkingDirectory $repoDir -PassThru -NoNewWindow
Start-Sleep -Seconds 2
if ($serverProc.HasExited) {
    Write-Host ("[错误] 本地服务启动后立即退出（退出码 {0}）。请检查端口 {1} 是否被占用，以及依赖是否已安装。" -f $serverProc.ExitCode, $Port) -ForegroundColor Red
    exit 1
}
Write-Host ("[OK] 本地服务已启动（PID {0}）。" -f $serverProc.Id) -ForegroundColor Green

try {
    if ($TunnelMode -eq "none") {
        Write-Host "未启用隧道。按 Ctrl+C 结束服务。"
        $serverProc.WaitForExit()
    } else {
        Write-Host ("[启动] 正在启动隧道：{0} {1}" -f $tunnelProgram, ($tunnelArgs -join " "))
        Write-Host "按 Ctrl+C 将同时停止隧道与本地服务。"
        & $tunnelProgram @tunnelArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Host ("[警告] 隧道进程已退出，退出码 {0}。" -f $LASTEXITCODE) -ForegroundColor Yellow
        }
    }
}
finally {
    if ($serverProc -and -not $serverProc.HasExited) {
        Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
        Write-Host "[清理] 已停止本地服务进程。" -ForegroundColor Cyan
    }
}
