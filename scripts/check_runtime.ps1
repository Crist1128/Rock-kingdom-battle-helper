param([switch]$NoUi)

# 独立于 Python、Node 和 Web 服务。即使其中一个不可用，也能展示修复说明。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$problems = New-Object 'System.Collections.Generic.List[string]'
$window = $null
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'

function Show-CheckProgress([int]$percent, [string]$text) {
    Write-Host $text
    if ($window) {
        $label.Text = $text
        $progress.Value = $percent
        $window.Refresh()
        [Windows.Forms.Application]::DoEvents()
    }
}

function Test-StartupPort([string]$address, [int]$port) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Parse($address), $port)
    try {
        $listener.ExclusiveAddressUse = $true
        $listener.Start()
    } catch {
        $problems.Add("端口 $port 已占用或不可用。若助手已启动，请直接访问已有页面。否则请先关闭占用该端口的程序。")
    } finally {
        $listener.Stop()
    }
}

try {
    if (-not $NoUi) {
        Add-Type -AssemblyName System.Windows.Forms
        $window = New-Object Windows.Forms.Form
        $window.Text = 'Rock PVP Helper · 启动检查'
        $window.StartPosition = 'CenterScreen'
        $window.FormBorderStyle = 'FixedDialog'
        $window.ControlBox = $false
        $window.ClientSize = New-Object Drawing.Size(410, 102)
        $label = New-Object Windows.Forms.Label
        $label.SetBounds(22, 22, 366, 24)
        $progress = New-Object Windows.Forms.ProgressBar
        $progress.SetBounds(22, 54, 366, 14)
        $window.Controls.AddRange(@($label, $progress))
        $window.Show()
    }
    Show-CheckProgress 10 '正在检查项目文件和端口'
    foreach ($item in @('backend\app\main.py','backend\pyproject.toml','frontend\package.json','frontend\package-lock.json')) {
        if (-not (Test-Path -LiteralPath (Join-Path $root $item) -PathType Leaf)) {
            $problems.Add("缺少 $item，请完整下载并解压项目。")
        }
    }
    Test-StartupPort '127.0.0.1' 8001
    Test-StartupPort '0.0.0.0' 5173

    Show-CheckProgress 30 '正在检查 Python 和后端依赖'
    $python = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $python -or $python.Source -like '*\Microsoft\WindowsApps\python.exe') {
        $problems.Add('未找到 Python。请安装 Python 3.12+ 并加入 PATH，或激活已有环境。')
    } elseif (Test-Path -LiteralPath "$root\backend" -PathType Container) {
        Push-Location -LiteralPath "$root\backend"
        try {
            $report = & $python.Source -X utf8 "$PSScriptRoot\check_runtime.py"
            $code = $LASTEXITCODE
            $report | ForEach-Object { Write-Host $_ }
            if ($code -ne 0) {
                $problems.Add(($report -join [Environment]::NewLine) + "`n请在项目根目录用 Python 3.12+ 运行 python -m pip install -e ./backend[dev]")
            }
        } finally { Pop-Location }
    }

    Show-CheckProgress 65 '正在检查 Node.js、npm 和前端依赖'
    if (-not (Get-Command npm.cmd -CommandType Application -ErrorAction SilentlyContinue)) {
        $problems.Add('未找到 npm.cmd，请安装包含 npm 的 Node.js，并重新打开终端。')
    } elseif (Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue) {
        $npmVersion = & npm.cmd --version
        if ($LASTEXITCODE -ne 0) { $problems.Add('npm 无法运行，请修复 Node.js 安装。') }
        else { Write-Host "npm $npmVersion" }
    }
    if (-not (Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue)) {
        $problems.Add('未找到 Node.js，请安装 Node.js 22 并加入 PATH。')
    } elseif (Test-Path -LiteralPath "$root\frontend\package.json") {
        Push-Location -LiteralPath "$root\frontend"
        try {
            $nodeVersion = & node.exe --version
            Write-Host "Node.js $nodeVersion"
            if ($LASTEXITCODE -ne 0 -or $nodeVersion -notmatch '^v(18|[2-9][0-9])\.') {
                $problems.Add('Node.js 版本不兼容。Vite 需要 18 或 20 以上，推荐安装 Node.js 22。')
            } else {
                $missing = & node.exe -e "const p=require('./package.json'),fs=require('fs'); for(const d of Object.keys({...p.dependencies,...p.devDependencies})) if(!fs.existsSync('node_modules/'+d+'/package.json')) console.log(d)"
                if ($LASTEXITCODE -ne 0 -or $missing -or -not (Test-Path -LiteralPath 'node_modules\.bin\vite.cmd')) {
                    $problems.Add("前端依赖缺失或不完整 $($missing -join ', ')。请进入 frontend 运行 npm.cmd ci --no-audit --no-fund")
                } else {
                    & node.exe -e "Promise.all(['vite','@vitejs/plugin-react','react','react-dom/client','react-router-dom'].map(m=>import(m))).catch(()=>process.exit(1))"
                    if ($LASTEXITCODE -ne 0) {
                        $problems.Add('前端核心组件加载失败。请使用 Node.js 22，在 frontend 运行 npm.cmd ci --no-audit --no-fund')
                    }
                }
            }
        } finally { Pop-Location }
    }
    Show-CheckProgress 100 '环境检查完成'
} catch {
    $problems.Add("启动检查异常，请核对项目和运行环境。$($_.Exception.Message)")
} finally {
    if ($window) { $window.Dispose() }
}
if ($problems.Count) {
    $message = $problems -join "`r`n`r`n"
    Write-Host $message -ForegroundColor Red
    if (-not $NoUi) {
        [void][Windows.Forms.MessageBox]::Show($message + "`r`n`r`n修复后请重新运行 start_dev.cmd。", '对战助手 · 启动检查未通过', 'OK', 'Warning')
    }
    exit 1
}
exit 0
