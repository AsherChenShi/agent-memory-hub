#Requires -Version 5.1
param([switch]$LaunchOnly)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Repository = 'https://github.com/AsherChenShi/agent-memory-hub'
# Keep the original fallback for callers importing the installer functions.
$Version = 'v0.3.0'
if ($MyInvocation.InvocationName -ne '.') {
    $Version = 'v1.2.0'
}
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Invoke-NativeQuiet {
    param([string]$Command, [string[]]$Arguments)
    # Windows PowerShell 5.1 can treat redirected native stderr as PS errors.
    $ErrorActionPreference = 'Continue'
    & $Command @Arguments 2>$null
}

function Find-Python {
    $probe = 'import sqlite3, sys; assert sys.version_info >= (3, 10); sqlite3.connect('':memory:'').execute(''CREATE VIRTUAL TABLE smoke USING fts5(content)''); sys.stdout.reconfigure(encoding=''utf-8''); print(sys.executable)'
    foreach ($name in @('py.exe', 'python.exe')) {
        foreach ($application in (Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
            # Skip the Microsoft Store invitation alias.
            if ($application.Source -like '*\Microsoft\WindowsApps\python.exe') { continue }
            $arguments = @('-X', 'utf8', '-c', $probe)
            if ($name -eq 'py.exe') { $arguments = @('-3') + $arguments }
            $result = Invoke-NativeQuiet $application.Source $arguments
            if ($LASTEXITCODE -eq 0 -and $result -is [string] -and [IO.File]::Exists($result)) {
                return $result
            }
        }
    }
    return $null
}

function Get-InstallerPython {
    $python = Find-Python
    if ($python) { return $python }
    $winget = Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($winget -and (Read-Host '未找到 Python 3.10+。是否使用 winget 安装 Python 3.12？[Y/n]') -match '^(y|yes)?$') {
        & $winget.Source install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements | Out-Host
        if ($LASTEXITCODE -eq 0) {
            $env:Path += ';' + ([Environment]::GetEnvironmentVariable('Path', 'Machine')) +
                ';' + ([Environment]::GetEnvironmentVariable('Path', 'User'))
            $python = Find-Python
            if ($python) { return $python }
            $standard = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312'
            $env:Path += ';' + $standard
            $python = Find-Python
            if ($python) { return $python }
        }
    }
    Start-Process 'https://www.python.org/downloads/windows/'
    throw '请安装 Python 3.10 或更新版本，然后重新双击安装器。'
}

function Invoke-HubPython {
    param([string]$Python, [string]$Script, [string[]]$Arguments = @())
    & $Python -X utf8 $Script @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "执行失败（退出码 $LASTEXITCODE）。请查看上方信息。" }
}

function Write-WindowsLaunchers {
    param([string]$Target, [string]$Python)
    [IO.File]::WriteAllText((Join-Path $Target 'indexes/windows-python.txt'), $Python, $Utf8)
    $escapedPython = $Python.Replace('%', '%%')
    foreach ($name in @('agent-memory-cli', 'agent-memory-mcp')) {
        $command = @(
            '@echo off'
            'chcp 65001 >nul'
            'setlocal DisableDelayedExpansion'
            ('"{0}" -X utf8 "%~dp0{1}" %*' -f $escapedPython, $name)
            'exit /b %ERRORLEVEL%'
        )
        [IO.File]::WriteAllText((Join-Path $Target "bin/$name.cmd"), (($command -join "`r`n") + "`r`n"), $Utf8)
    }
    $launcher = @(
        '@echo off'
        'chcp 65001 >nul'
        'setlocal DisableDelayedExpansion'
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install-windows.ps1" -LaunchOnly'
        'set "AMH_EXIT=%ERRORLEVEL%"'
        'if not "%AMH_EXIT%"=="0" pause'
        'exit /b %AMH_EXIT%'
    )
    [IO.File]::WriteAllText((Join-Path $Target 'Start-Agent-Memory-Hub-UI.bat'), (($launcher -join "`r`n") + "`r`n"), $Utf8)
}

function Initialize-Hub {
    param([string]$Target, [string]$Python)
    $sourceScript = Join-Path $Target 'scripts/install-windows.ps1'
    if (!(Test-Path -LiteralPath $sourceScript -PathType Leaf)) {
        throw "下载的源码版本缺少 Windows 支持。请检查 GitHub Release $Version 的源码资产。"
    }
    Invoke-HubPython $Python (Join-Path $Target 'scripts/initialize_layout.py')
    Invoke-HubPython $Python (Join-Path $Target 'bin/agent-memory-mcp') @('index')
    Invoke-HubPython $Python (Join-Path $Target 'bin/agent-memory-cli') @('doctor', '--portable')
    Write-WindowsLaunchers $Target $Python
}

function Receive-Release {
    param([string]$Stage)
    $asset = "agent-memory-hub-$Version"
    $zip = Join-Path $Stage 'source.zip'
    $unpacked = Join-Path $Stage 'archive'
    # GitHub requires TLS 1.2 on systems where .NET defaults still use TLS 1.0.
    $tls = [Net.ServicePointManager]::SecurityProtocol
    $ProgressPreference = 'SilentlyContinue'
    try {
        [Net.ServicePointManager]::SecurityProtocol = $tls -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri "$Repository/releases/download/$Version/$asset.zip" -OutFile $zip -TimeoutSec 120
    } finally {
        [Net.ServicePointManager]::SecurityProtocol = $tls
    }
    Expand-Archive -LiteralPath $zip -DestinationPath $unpacked
    return (Join-Path $unpacked $asset)
}

function Install-Hub {
    param([string]$Target, [string]$Python, [string]$Git)
    $marker = Join-Path $Target '.amh-install'
    if (Test-Path -LiteralPath $Target) {
        $item = Get-Item -LiteralPath $Target -Force
        if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            !(Test-Path -LiteralPath $marker -PathType Leaf)) {
            throw "安装目录已存在且未由安装器管理。现有数据已保留。安装器需要可用的目标目录。$Target"
        }
        $revision = Get-Content -LiteralPath $marker -Raw -Encoding UTF8
        if ($Git -and (Test-Path -LiteralPath (Join-Path $Target '.git') -PathType Container)) {
            $branch = Invoke-NativeQuiet $Git @('-C', $Target, 'branch', '--show-current')
            $origin = Invoke-NativeQuiet $Git @('-C', $Target, 'config', '--get', 'remote.origin.url')
            if ($branch -ne 'main' -or $origin -ne "$Repository.git") {
                throw '现有 Git 安装的分支或来源已变更。请先检查该目录。'
            }
            & $Git -C $Target pull --ff-only origin main | Out-Host
            if ($LASTEXITCODE -ne 0) { throw 'Git 更新失败。请检查网络或安装目录中的本地改动。' }
            $revision = Invoke-NativeQuiet $Git @('-C', $Target, 'rev-parse', 'HEAD')
        }
        Initialize-Hub $Target $Python
        [IO.File]::WriteAllText($marker, [string]$revision, $Utf8)
        return
    }

    $parent = Split-Path -Parent $Target
    [IO.Directory]::CreateDirectory($parent) | Out-Null
    $stage = Join-Path $parent ('.amh-install-' + [Guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($stage) | Out-Null
    try {
        $source = $null
        $revision = $Version
        if ($Git) {
            $clone = Join-Path $stage 'checkout'
            & $Git -c core.autocrlf=false clone --depth 1 --branch main "$Repository.git" $clone | Out-Host
            if ($LASTEXITCODE -eq 0) {
                $source = $clone
                $revision = Invoke-NativeQuiet $Git @('-C', $clone, 'rev-parse', 'HEAD')
            }
        }
        if (!$source) {
            Write-Host "正在下载 GitHub Release $Version …"
            $source = Receive-Release $stage
        }
        Initialize-Hub $source $Python
        [IO.File]::WriteAllText((Join-Path $source '.amh-install'), [string]$revision, $Utf8)
        # Directory.Move fails if another installer created the destination.
        [IO.Directory]::Move($source, $Target)
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}

function Get-LaunchLink {
    param([string]$Line)
    if ($Line -match '^Open the local governance console: (http://127\.0\.0\.1:([0-9]+)/launch\?token=[A-Za-z0-9_-]{43})$') {
        return @{ Url = $Matches[1]; Port = [int]$Matches[2] }
    }
    throw '控制台未返回有效的启动链接。'
}

function Confirm-Console {
    param([int]$Port)
    $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/")
    $request.Proxy = $null
    $request.Timeout = 3000
    $response = $request.GetResponse()
    try {
        if ([int]$response.StatusCode -ne 200) { throw '控制台未通过启动检查。' }
    } finally {
        $response.Dispose()
    }
}

function Open-Console {
    param([string]$Target, [string]$Python)
    $cli = Join-Path $Target 'bin/agent-memory-cli'
    $stateFile = Join-Path $Target 'indexes/windows-ui.json'
    $revision = [string](Get-Content -LiteralPath (Join-Path $Target '.amh-install') -Raw -Encoding UTF8)
    $link = $null
    if (Test-Path -LiteralPath $stateFile -PathType Leaf) {
        try {
            $state = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $running = Get-Process -Id $state.pid -ErrorAction Stop
            if ($running.StartTime.Ticks.ToString() -eq $state.started) {
                $line = Invoke-NativeQuiet $Python @('-X', 'utf8', $cli, 'ui', '--reopen', '--no-open', '--port', $state.port)
                if ($LASTEXITCODE -eq 0) {
                    if ($revision -eq $state.revision) {
                        $link = Get-LaunchLink $line
                    } else {
                        # The process was started by this installer, but still runs the previous build.
                        $running.Kill()
                        $running.WaitForExit()
                    }
                }
            }
        } catch {
            # Stale state means the former console must be started again.
        }
    }

    if (!$link) {
        $config = New-Object System.Diagnostics.ProcessStartInfo
        $config.FileName = $Python
        $config.Arguments = '-X utf8 "' + $cli + '" ui --no-open'
        $config.UseShellExecute = $false
        $config.CreateNoWindow = $true
        $config.RedirectStandardOutput = $true
        $config.RedirectStandardError = $true
        $config.StandardOutputEncoding = $Utf8
        $config.StandardErrorEncoding = $Utf8
        $process = [Diagnostics.Process]::Start($config)
        try {
            $line = $process.StandardOutput.ReadLineAsync()
            if (!$line.Wait(30000)) { throw '等待控制台启动超时。' }
            if (!$line.Result) { throw ("控制台启动失败。 " + $process.StandardError.ReadToEnd()) }
            $link = Get-LaunchLink $line.Result
            Confirm-Console $link.Port
            $state = @{ pid = $process.Id; started = $process.StartTime.Ticks.ToString(); port = $link.Port; revision = $revision }
            [IO.File]::WriteAllText($stateFile, ($state | ConvertTo-Json -Compress), $Utf8)
        } catch {
            if (!$process.HasExited) { $process.Kill(); $process.WaitForExit() }
            throw
        } finally {
            $process.Dispose()
        }
    } else {
        Confirm-Console $link.Port
    }

    # The one-time link authorizes this browser and redirects to the verified root.
    if ($env:AMH_INSTALL_NO_OPEN -eq '1') {
        Write-Host $link.Url
    } else {
        try { Start-Process $link.Url }
        catch { Write-Host "请在浏览器打开此一次性链接：$($link.Url)" }
    }
    Write-Host "治理中心   http://127.0.0.1:$($link.Port)/"
}

function Start-HubSetup {
    [Console]::OutputEncoding = $Utf8
    $OutputEncoding = $Utf8
    if ($LaunchOnly) {
        $target = Split-Path -Parent $PSScriptRoot
        $python = Get-Content -LiteralPath (Join-Path $target 'indexes/windows-python.txt') -Raw -Encoding UTF8
        if (![IO.File]::Exists($python)) { $python = Get-InstallerPython }
    } else {
        Write-Host 'Agent Memory Hub · Windows 安装'
        $target = Join-Path $env:USERPROFILE '.agent-memory-hub'
        $python = Get-InstallerPython
        $git = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue
        Install-Hub $target $python $(if ($git) { $git.Source } else { '' })
    }
    Open-Console $target $python
    Write-Host "下次打开   $target\Start-Agent-Memory-Hub-UI.bat"
}

if ($MyInvocation.InvocationName -ne '.') {
    try { Start-HubSetup }
    catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
}
