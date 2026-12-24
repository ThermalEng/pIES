# pIES Windows 单机一键一致性备份、校验、恢复、升级与回滚运维工具
#
# 设计原则：
# - 兼容 Windows PowerShell 5.1 与 PowerShell 7+（本文件严格保持 UTF-8 BOM + CRLF）。
# - 宿主机零 Python / psql 客户端依赖，仅依赖 Docker Desktop（Docker Compose v2）与系统内置 tar.exe。
# - backup / restore / upgrade 期间停止 web + backend 写入面（停写失败立即中止），确保 PostgreSQL 与 /data/objects 强一致；
#   restore 将清库 DDL 与 pg_restore 导出 SQL 合并在单个 psql --single-transaction 事务内执行，任一步失败均回滚保留原库。
# - upgrade 同步打标保留应用及已就绪插件镜像（pies-rollback-*），切换期间不重新开放写入；rollback 复用本地保留镜像秒级回切。
# - 备份包格式：ies.ops-backup@1.0.0（与 scripts/pies-ops.sh 100% 跨平台互通）。

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("backup", "verify", "restore", "upgrade", "rollback", "help", "")]
    [string]$Command = "help",

    [Parameter(Position = 1)]
    [string]$Archive = "",

    [string]$RepoDir = "",
    [string]$ComposeProject = "",
    [string[]]$ComposeFile = @(),
    [string]$EnvFile = "",
    [string]$DeployConfig = "",

    [string]$Out = "",
    [int]$Keep = 0,
    [switch]$NoRestart,
    [switch]$Yes,
    [switch]$SkipSafetyBackup,
    [switch]$RestoreEnv,
    [string]$Tag = "",
    [string]$Branch = "",
    [switch]$AllowDirty,
    [switch]$AutoRollback
)

$ErrorActionPreference = "Stop"
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {}

function Write-Info([string]$Msg) { Write-Host "[pies-ops] $Msg" -ForegroundColor Cyan }
function Write-Ok([string]$Msg)   { Write-Host "[完成] $Msg" -ForegroundColor Green }
function Write-Warn([string]$Msg) { Write-Host "[提示] $Msg" -ForegroundColor Yellow }
function Stop-Fail([string]$Msg)  { Write-Host "[错误] $Msg" -ForegroundColor Red; exit 1 }

function Show-Usage {
    @"
pIES Windows 单机一键一致性运维工具

用法：
  powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 <子命令> [参数]

子命令：
  backup   [-Out <目录|文件>] [-Keep <N>] [-NoRestart]
           短停 web+backend，生成强一致备份包（PostgreSQL + /data/objects + 宿主机配置 + 外部 .sha256）并自动拉起服务

  verify   -Archive <备份包.tar.gz>
           只读校验外部 .sha256、manifest.json 契约与必备文件清单、objects.tar.gz 及 pg_restore --list 可读性

  restore  -Archive <备份包.tar.gz> [-Yes] [-SkipSafetyBackup] [-RestoreEnv]
           校验后按需先还原配置并自动打 pre-restore 兜底快照，在单个 PostgreSQL 事务内清库并还原 db.dump、原子替换 /data/objects 并拉起全栈

  upgrade  [-Tag <标签> | -Branch <分支>] [-AllowDirty] [-AutoRollback]
           保留应用与全部就绪插件旧镜像标签 pies-rollback-*，停写备份（切换期间不重新开放写入），源码模式拉取代码重建，镜像模式预拉取并校验最低前置版本后切换验证 /api/readyz

  rollback [-Archive <备份包.tar.gz>] [-Yes]
           读取最近一次 upgrade 记录，切回原提交（或恢复镜像版本 PIES_VERSION）、优先复用本地 pies-rollback-* 应用与插件镜像并恢复升级前快照

通用选项：
  -RepoDir <路径>           指定 pIES 仓库目录（默认脚本上级目录）
  -ComposeProject <项目名>  指定 Docker Compose 项目名（默认使用 docker-compose.yml 的 name: pies）
  -ComposeFile <文件[]>     指定 Compose 文件（默认 <RepoDir>\docker-compose.yml）
  -EnvFile <文件>           指定宿主机 .env 文件路径（默认 <RepoDir>\.env）
  -DeployConfig <文件>      指定宿主机自定义 pies.toml 路径（也可通过环境变量 PIES_HOST_DEPLOY_CONFIG_FILE 指定）
"@ | Write-Host
}

if ($Command -eq "" -or $Command -eq "help") {
    Show-Usage
    exit 0
}

if ([string]::IsNullOrWhiteSpace($RepoDir)) {
    $RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    $RepoDir = (Resolve-Path $RepoDir).Path
}

if ($ComposeFile.Count -eq 0) {
    $ComposeFile = @((Join-Path $RepoDir "docker-compose.yml"))
}
if ([string]::IsNullOrWhiteSpace($EnvFile)) {
    $EnvFile = Join-Path $RepoDir ".env"
}
if ([string]::IsNullOrWhiteSpace($DeployConfig) -and -not [string]::IsNullOrWhiteSpace($env:PIES_HOST_DEPLOY_CONFIG_FILE)) {
    $DeployConfig = $env:PIES_HOST_DEPLOY_CONFIG_FILE
}

if (-not (Test-Path -LiteralPath $ComposeFile[0])) {
    Stop-Fail "未找到 Compose 文件：$($ComposeFile[0])"
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Stop-Fail "缺少必需命令：docker"
}
if (-not (Get-Command tar -ErrorAction SilentlyContinue)) {
    Stop-Fail "缺少必需命令：tar"
}

function Get-ComposeBaseArgs {
    $argsList = New-Object System.Collections.Generic.List[string]
    $argsList.Add("compose")
    if (-not [string]::IsNullOrWhiteSpace($ComposeProject)) {
        $argsList.Add("-p")
        $argsList.Add($ComposeProject)
    }
    if (Test-Path -LiteralPath $EnvFile) {
        $argsList.Add("--env-file")
        $argsList.Add($EnvFile)
    }
    foreach ($f in $ComposeFile) {
        $argsList.Add("-f")
        $argsList.Add($f)
    }
    return ,$argsList.ToArray()
}

function Upsert-EnvVar([string]$Key, [string]$Val) {
    $lines = New-Object System.Collections.Generic.List[string]
    $replaced = $false
    if (Test-Path -LiteralPath $EnvFile) {
        foreach ($line in (Get-Content -LiteralPath $EnvFile -Encoding UTF8)) {
            if (-not $replaced -and $line -match "^$([regex]::Escape($Key))=") {
                $lines.Add("$Key=$Val")
                $replaced = $true
            } else {
                $lines.Add($line)
            }
        }
    }
    if (-not $replaced) {
        $lines.Add("$Key=$Val")
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($EnvFile, (($lines -join "`n") + "`n"), $utf8NoBom)
}

function Get-ImageLabel([string]$ImageRef, [string]$LabelKey) {
    $raw = (& docker inspect $ImageRef --format '{{json .Config.Labels}}' 2>$null)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($raw -join ""))) {
        return ""
    }
    try {
        $obj = (($raw -join "`n").Trim() | ConvertFrom-Json)
        if ($null -ne $obj -and $null -ne $obj.$LabelKey) {
            return ([string]$obj.$LabelKey).Trim()
        }
    } catch {}
    return ""
}

function Test-ImageDeployment {
    if ((Test-Path -LiteralPath $ComposeFile[0] -PathType Leaf) -and (Select-String -LiteralPath $ComposeFile[0] -Pattern '^\s*build:' -Quiet)) {
        return $false
    }
    $dockerfile = Join-Path (Join-Path $RepoDir "backend") "Dockerfile"
    if (-not (Test-Path -LiteralPath $dockerfile -PathType Leaf)) {
        return $true
    }
    $prefix = Read-EnvVar "PIES_IMAGE_PREFIX" ""
    if (-not [string]::IsNullOrWhiteSpace($prefix)) {
        return $true
    }
    return $false
}

function Test-SemverLt([string]$A, [string]$B) {
    $ca = ($A -replace '^v', '') -replace '-.*$', ''
    $cb = ($B -replace '^v', '') -replace '-.*$', ''
    if ($ca -notmatch '^(\d+)\.(\d+)\.(\d+)$') { return $false }
    $a1 = [int]$Matches[1]; $a2 = [int]$Matches[2]; $a3 = [int]$Matches[3]
    if ($cb -notmatch '^(\d+)\.(\d+)\.(\d+)$') { return $false }
    $b1 = [int]$Matches[1]; $b2 = [int]$Matches[2]; $b3 = [int]$Matches[3]
    if ($a1 -ne $b1) { return ($a1 -lt $b1) }
    if ($a2 -ne $b2) { return ($a2 -lt $b2) }
    return ($a3 -lt $b3)
}

function Invoke-DC {
    param([string[]]$SubArgs)
    $all = (Get-ComposeBaseArgs) + $SubArgs
    & docker @all
    if ($LASTEXITCODE -ne 0) {
        throw "docker $($all -join ' ') failed with exit code $LASTEXITCODE"
    }
}

function Invoke-DCOutput {
    param([string[]]$SubArgs)
    $all = (Get-ComposeBaseArgs) + $SubArgs
    $out = & docker @all 2>$null
    return ($out -join "`n").Trim()
}

function Test-ServiceRunning([string]$Service) {
    return -not [string]::IsNullOrWhiteSpace((Invoke-DCOutput @("ps", "-q", "--status", "running", $Service)))
}

function Stop-RunningServicesStrict([string[]]$Services) {
    $toStop = @()
    foreach ($svc in $Services) {
        if (Test-ServiceRunning $svc) {
            $toStop += $svc
        }
    }
    if ($toStop.Count -gt 0) {
        Invoke-DC (@("stop") + $toStop)
    }
}

function Invoke-DCBinaryToFile {
    param(
        [string[]]$SubArgs,
        [string]$OutFile,
        [bool]$Append = $false
    )
    $all = (Get-ComposeBaseArgs) + $SubArgs
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "docker"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $escaped = $all | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }
    $psi.Arguments = ($escaped -join " ")
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    $errTask = $proc.StandardError.ReadToEndAsync()
    $mode = if ($Append) { [System.IO.FileMode]::Append } else { [System.IO.FileMode]::Create }
    $fs = [System.IO.File]::Open($OutFile, $mode, [System.IO.FileAccess]::Write)
    try {
        $proc.StandardOutput.BaseStream.CopyTo($fs)
    } finally {
        $fs.Dispose()
    }
    $proc.WaitForExit()
    $errText = $errTask.Result
    if ($proc.ExitCode -ne 0) {
        throw "docker $($all -join ' ') failed (exit=$($proc.ExitCode)): $errText"
    }
}

function Invoke-DCFileToFile {
    param(
        [string[]]$SubArgs,
        [string]$InFile,
        [string]$OutFile,
        [bool]$Append = $false
    )
    $all = (Get-ComposeBaseArgs) + $SubArgs
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "docker"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $escaped = $all | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }
    $psi.Arguments = ($escaped -join " ")
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    $errTask = $proc.StandardError.ReadToEndAsync()
    $mode = if ($Append) { [System.IO.FileMode]::Append } else { [System.IO.FileMode]::Create }
    $outFs = [System.IO.File]::Open($OutFile, $mode, [System.IO.FileAccess]::Write)
    $copyOutTask = $proc.StandardOutput.BaseStream.CopyToAsync($outFs)
    $inFs = [System.IO.File]::OpenRead($InFile)
    try {
        $inFs.CopyTo($proc.StandardInput.BaseStream)
        $proc.StandardInput.Close()
        $copyOutTask.Wait()
    } finally {
        $inFs.Dispose()
        $outFs.Dispose()
    }
    $proc.WaitForExit()
    $errText = $errTask.Result
    if ($proc.ExitCode -ne 0) {
        throw "docker $($all -join ' ') failed (exit=$($proc.ExitCode)): $errText"
    }
}

function Invoke-DCFileToStdin {
    param(
        [string[]]$SubArgs,
        [string]$InFile
    )
    $all = (Get-ComposeBaseArgs) + $SubArgs
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "docker"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $escaped = $all | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }
    $psi.Arguments = ($escaped -join " ")
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    $outTask = $proc.StandardOutput.ReadToEndAsync()
    $errTask = $proc.StandardError.ReadToEndAsync()
    $fs = [System.IO.File]::OpenRead($InFile)
    try {
        $fs.CopyTo($proc.StandardInput.BaseStream)
        $proc.StandardInput.Close()
    } finally {
        $fs.Dispose()
    }
    $proc.WaitForExit()
    $errText = $errTask.Result
    $outText = $outTask.Result
    if ($proc.ExitCode -ne 0) {
        throw "docker $($all -join ' ') failed (exit=$($proc.ExitCode)): $errText $outText"
    }
}

function Read-EnvVar([string]$Key, [string]$DefaultVal = "") {
    if (-not (Test-Path -LiteralPath $EnvFile)) { return $DefaultVal }
    $val = $DefaultVal
    foreach ($line in Get-Content -LiteralPath $EnvFile -Encoding UTF8) {
        $t = $line.Trim()
        if ($t -eq "" -or $t.StartsWith("#")) { continue }
        $idx = $t.IndexOf("=")
        if ($idx -gt 0) {
            $k = $t.Substring(0, $idx).Trim()
            if ($k -eq $Key) {
                $v = $t.Substring($idx + 1).Trim()
                if (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'"))) {
                    $v = $v.Substring(1, $v.Length - 2)
                }
                if ($v -ne "") { $val = $v }
            }
        }
    }
    return $val
}

function Get-Sha256Hex([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function New-TempWorkDir {
    $dir = Join-Path ([System.IO.Path]::GetTempPath()) ("pies-ops-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    return $dir
}

function Get-ServiceImageInfo([string]$Service) {
    $cid = (Invoke-DCOutput @("ps", "-q", $Service)).Split("`n")[0].Trim()
    if ([string]::IsNullOrWhiteSpace($cid)) {
        return @{ name = ""; id = "" }
    }
    $raw = (& docker inspect --format "{{.Config.Image}}|{{.Image}}" $cid 2>$null)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($raw)) {
        return @{ name = ""; id = "" }
    }
    $parts = $raw.Trim().Split("|", 2)
    return @{ name = $parts[0]; id = if ($parts.Length -gt 1) { $parts[1] } else { "" } }
}

function Get-PiesVersion {
    $ver = Invoke-DCOutput @("exec", "-T", "backend", "python3", "-c", "import iesplan; print(iesplan.__version__)")
    if (-not [string]::IsNullOrWhiteSpace($ver)) { return $ver.Trim() }
    $pyproj = Join-Path $RepoDir "backend\pyproject.toml"
    if (Test-Path -LiteralPath $pyproj) {
        foreach ($line in Get-Content -LiteralPath $pyproj -Encoding UTF8) {
            if ($line -match '^\s*version\s*=\s*"([^"]+)"') { return $Matches[1] }
        }
    }
    $imgInfo = Get-ServiceImageInfo "backend"
    if (-not [string]::IsNullOrWhiteSpace($imgInfo.name)) {
        $lblVer = Get-ImageLabel $imgInfo.name "org.opencontainers.image.version"
        if (-not [string]::IsNullOrWhiteSpace($lblVer)) { return $lblVer }
        $lblTag = Get-ImageLabel $imgInfo.name "fun.maopao.pies.release-tag"
        if (-not [string]::IsNullOrWhiteSpace($lblTag)) { return $lblTag }
    }
    return "unknown"
}

function Get-ReadyPluginImages([string]$DbUser, [string]$DbName) {
    $raw = Invoke-DCOutput @("exec", "-T", "postgres", "psql", "-U", $DbUser, "-d", $DbName, "-Atc", "SELECT DISTINCT image_ref FROM local_artifacts WHERE install_status = 'ready' AND image_ref IS NOT NULL AND image_ref <> '' ORDER BY image_ref;")
    if ([string]::IsNullOrWhiteSpace($raw)) { return @() }
    return @($raw.Split("`n") | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" })
}

function Ensure-PostgresReady([string]$DbUser, [string]$DbName) {
    if (-not (Test-ServiceRunning "postgres")) {
        Write-Info "postgres 未运行，正在拉起 postgres..."
        Invoke-DC @("up", "-d", "postgres")
    }
    for ($i = 0; $i -lt 40; $i++) {
        $all = (Get-ComposeBaseArgs) + @("exec", "-T", "postgres", "pg_isready", "-U", $DbUser, "-d", $DbName)
        & docker @all 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return }
        Start-Sleep -Seconds 1
    }
    Stop-Fail "等待 postgres 就绪超时"
}

function Wait-BackendReady([int]$TimeoutSec = 180) {
    Write-Info "等待 backend /api/readyz 就绪（最多 ${TimeoutSec}s）..."
    $elapsed = 0
    while ($elapsed -lt $TimeoutSec) {
        $all = (Get-ComposeBaseArgs) + @("exec", "-T", "backend", "python3", "-c", "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8000/api/readyz', timeout=3); exit(0 if r.status == 200 else 1)")
        & docker @all 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Ok "backend /api/readyz 已就绪"
            return $true
        }
        Start-Sleep -Seconds 2
        $elapsed += 2
    }
    return $false
}

function Invoke-Backup([string]$OutArg, [int]$KeepArg, [bool]$NoRestartFlag) {
    $dbName = Read-EnvVar "PIES_DB_NAME" "pies"
    $dbUser = Read-EnvVar "PIES_DB_USER" "pies"
    Ensure-PostgresReady -DbUser $dbUser -DbName $dbName

    $ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
    $piesVer = Get-PiesVersion
    $gitCommit = ""
    $gitRef = ""
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $gitCommit = (& git -C $RepoDir rev-parse HEAD 2>$null)
        if ($LASTEXITCODE -eq 0) {
            $gitCommit = $gitCommit.Trim()
            $gitRef = (& git -C $RepoDir symbolic-ref --short HEAD 2>$null)
            if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($gitRef)) {
                $gitRef = "detached"
            } else {
                $gitRef = $gitRef.Trim()
            }
        } else {
            $gitCommit = ""
        }
    }

    if ([string]::IsNullOrWhiteSpace($OutArg)) {
        $outDir = Join-Path $RepoDir "backups"
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
        $outPath = Join-Path $outDir "pies-backup-$ts-$piesVer.tar.gz"
    } elseif ((Test-Path -LiteralPath $OutArg -PathType Container) -or $OutArg.EndsWith("\") -or $OutArg.EndsWith("/")) {
        $outDir = $OutArg.TrimEnd("\", "/")
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
        $outPath = Join-Path $outDir "pies-backup-$ts-$piesVer.tar.gz"
    } else {
        $outDir = Split-Path -Parent $OutArg
        if (-not [string]::IsNullOrWhiteSpace($outDir)) {
            New-Item -ItemType Directory -Path $outDir -Force | Out-Null
        }
        $outPath = $OutArg
    }

    $imgBackend = Get-ServiceImageInfo "backend"
    $imgWeb = Get-ServiceImageInfo "web"
    $imgJr = Get-ServiceImageInfo "job_runner"

    $wasWebRunning = Test-ServiceRunning "web"
    $wasBackendRunning = Test-ServiceRunning "backend"
    $toRestart = @()
    if (-not $NoRestartFlag) {
        if ($wasBackendRunning) { $toRestart += "backend" }
        if ($wasWebRunning) { $toRestart += "web" }
    }

    $stageDir = New-TempWorkDir
    $pkgDir = Join-Path $stageDir "pies-backup"
    $cfgDir = Join-Path $pkgDir "config"
    New-Item -ItemType Directory -Path $cfgDir -Force | Out-Null

    try {
        if ($wasWebRunning -or $wasBackendRunning) {
            Write-Info "短停 web / backend 以冻结写入面，确保数据库与对象存储强一致..."
            Stop-RunningServicesStrict @("web", "backend")
        }

        Write-Info "导出 PostgreSQL 逻辑快照 (pg_dump -Fc)..."
        $dumpPath = Join-Path $pkgDir "db.dump"
        Invoke-DCBinaryToFile -SubArgs @("exec", "-T", "postgres", "pg_dump", "-U", $dbUser, "-d", $dbName, "-Fc", "--no-owner", "--no-acl") -OutFile $dumpPath
        if ((Get-Item -LiteralPath $dumpPath).Length -eq 0) {
            Stop-Fail "pg_dump 导出的 db.dump 为空"
        }

        $migRaw = Invoke-DCOutput @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", $dbName, "-Atc", "SELECT version FROM schema_migrations ORDER BY applied_at ASC, version ASC;")
        $migrations = @()
        if (-not [string]::IsNullOrWhiteSpace($migRaw)) {
            $migrations = @($migRaw.Split("`n") | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" })
        }

        Write-Info "打包受管对象存储 (/data/objects)..."
        $objPath = Join-Path $pkgDir "objects.tar.gz"
        Invoke-DCBinaryToFile -SubArgs @("run", "--rm", "--no-deps", "-T", "--entrypoint", "sh", "backend", "-c", "mkdir -p /data/objects && tar -C /data -czf - objects") -OutFile $objPath

        $relFiles = New-Object System.Collections.Generic.List[string]
        $relFiles.Add("db.dump")
        $relFiles.Add("objects.tar.gz")
        if (Test-Path -LiteralPath $EnvFile) {
            Copy-Item -LiteralPath $EnvFile -Destination (Join-Path $cfgDir ".env") -Force
            $relFiles.Add("config/.env")
        }
        if (-not [string]::IsNullOrWhiteSpace($DeployConfig)) {
            if (-not (Test-Path -LiteralPath $DeployConfig)) {
                Stop-Fail "指定的宿主机部署配置文件不存在：$DeployConfig"
            }
            Copy-Item -LiteralPath $DeployConfig -Destination (Join-Path $cfgDir "pies.toml") -Force
            $relFiles.Add("config/pies.toml")
        }

        $manifest = [ordered]@{
            schema            = "ies.ops-backup"
            schema_version    = "1.0.0"
            created_at        = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
            pies_version      = $piesVer
            git_ref           = $gitRef
            git_commit        = $gitCommit
            db_name           = $dbName
            schema_migrations = @($migrations)
            images            = [ordered]@{
                backend    = [ordered]@{ name = $imgBackend.name; id = $imgBackend.id }
                web        = [ordered]@{ name = $imgWeb.name; id = $imgWeb.id }
                job_runner = [ordered]@{ name = $imgJr.name; id = $imgJr.id }
            }
            files             = @($relFiles.ToArray())
        }
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText((Join-Path $pkgDir "manifest.json"), ($manifest | ConvertTo-Json -Depth 10), $utf8NoBom)

        $tmpArchive = "$outPath.tmp"
        & tar -C $stageDir -czf $tmpArchive pies-backup
        if ($LASTEXITCODE -ne 0) { Stop-Fail "tar 打包备份归档失败" }
        Move-Item -LiteralPath $tmpArchive -Destination $outPath -Force

        $arcSha = Get-Sha256Hex $outPath
        $arcBase = Split-Path -Leaf $outPath
        [System.IO.File]::WriteAllText("$outPath.sha256", "$arcSha  $arcBase`n", $utf8NoBom)
    } finally {
        if ($toRestart.Count -gt 0) {
            Write-Info "恢复启动服务 ($($toRestart -join ' '))..."
            Invoke-DC (@("up", "-d") + $toRestart)
            if ($wasBackendRunning) {
                [void](Wait-BackendReady 120)
            }
        }
        if (Test-Path -LiteralPath $stageDir) {
            Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if ($KeepArg -gt 0) {
        $oldList = Get-ChildItem -LiteralPath $outDir -Filter "pies-backup-*.tar.gz" | Sort-Object LastWriteTime -Descending | Select-Object -Skip $KeepArg
        foreach ($item in $oldList) {
            Remove-Item -LiteralPath $item.FullName -Force -ErrorAction SilentlyContinue
            Remove-Item -LiteralPath "$($item.FullName).sha256" -Force -ErrorAction SilentlyContinue
        }
    }

    Write-Ok "一致性备份完成：$outPath (sha256=$($arcSha.Substring(0, 16))...)"
    return $outPath
}

function Invoke-Verify([string]$ArchivePath, [bool]$KeepWorkDir = $false) {
    if (-not (Test-Path -LiteralPath $ArchivePath)) {
        Stop-Fail "备份包不存在：$ArchivePath"
    }
    $shaFile = "$ArchivePath.sha256"
    if (Test-Path -LiteralPath $shaFile) {
        $expected = ((Get-Content -LiteralPath $shaFile -TotalCount 1).Trim().Split(" ", [System.StringSplitOptions]::RemoveEmptyEntries)[0]).ToLowerInvariant()
        $actual = Get-Sha256Hex $ArchivePath
        if ($expected -ne $actual) {
            Stop-Fail "归档伴生校验和不匹配：expected=$expected actual=$actual"
        }
        Write-Info "伴生 .sha256 校验通过"
    }

    $workDir = New-TempWorkDir
    $succeeded = $false
    try {
        & tar -xzf $ArchivePath -C $workDir
        if ($LASTEXITCODE -ne 0) { Stop-Fail "解压备份包失败：$ArchivePath" }
        $pkgDir = Join-Path $workDir "pies-backup"
        $manifestPath = Join-Path $pkgDir "manifest.json"
        if (-not (Test-Path -LiteralPath $manifestPath)) { Stop-Fail "备份包缺少 pies-backup/manifest.json" }

        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($manifest.schema -ne "ies.ops-backup" -or $manifest.schema_version -ne "1.0.0") {
            Stop-Fail "不支持的备份包契约：$($manifest.schema)@$($manifest.schema_version)"
        }
        if (-not ($manifest.files -is [System.Array])) {
            Stop-Fail "清单 files 字段非法：必须为非空字符串数组"
        }
        $relList = @()
        foreach ($entry in $manifest.files) {
            if (-not ($entry -is [string]) -or [string]::IsNullOrWhiteSpace($entry)) {
                Stop-Fail "清单 files 数组包含非法元素"
            }
            $relList += $entry
        }
        foreach ($req in @("db.dump", "objects.tar.gz")) {
            if ($relList -notcontains $req) { Stop-Fail "清单缺少必备项：$req" }
        }
        foreach ($rel in $relList) {
            $fp = Join-Path $pkgDir ($rel -replace "/", "\")
            if (-not (Test-Path -LiteralPath $fp)) { Stop-Fail "清单声明的文件缺失：$rel" }
        }

        $objTar = Join-Path $pkgDir "objects.tar.gz"
        & tar -tzf $objTar >$null
        if ($LASTEXITCODE -ne 0) { Stop-Fail "objects.tar.gz 归档损坏" }

        $dumpPath = Join-Path $pkgDir "db.dump"
        if (Test-ServiceRunning "postgres") {
            Invoke-DCFileToStdin -SubArgs @("exec", "-T", "postgres", "pg_restore", "--list") -InFile $dumpPath
        } else {
            Invoke-DCFileToStdin -SubArgs @("run", "--rm", "--no-deps", "-T", "--entrypoint", "pg_restore", "postgres", "--list") -InFile $dumpPath
        }
        $succeeded = $true
        Write-Ok "备份包校验通过：$ArchivePath"
        if ($KeepWorkDir) {
            return @{ WorkDir = $workDir; PkgDir = $pkgDir }
        }
    } finally {
        if (-not ($KeepWorkDir -and $succeeded)) {
            if (Test-Path -LiteralPath $workDir) {
                Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    return $null
}

function Invoke-Restore([string]$ArchivePath, [bool]$YesFlag, [bool]$SkipSafetyFlag, [bool]$RestoreEnvFlag) {
    if (-not (Test-Path -LiteralPath $ArchivePath)) {
        Stop-Fail "备份包不存在：$ArchivePath"
    }

    Write-Info "步骤 1/5：预校验备份包完整性..."
    $verified = Invoke-Verify -ArchivePath $ArchivePath -KeepWorkDir $true
    $workDir = $verified.WorkDir
    $pkgDir = $verified.PkgDir

    try {
        if (-not $YesFlag) {
            $ans = Read-Host "即将用 $ArchivePath 覆盖当前 PostgreSQL 数据库与 /data/objects，是否继续？[y/N]"
            if ($ans -notin @("y", "Y", "yes")) { Stop-Fail "用户取消恢复操作" }
        }

        $hadEnvBefore = Test-Path -LiteralPath $EnvFile
        if (-not $hadEnvBefore) {
            $envSrc = Join-Path $pkgDir "config\.env"
            if (Test-Path -LiteralPath $envSrc) {
                Copy-Item -LiteralPath $envSrc -Destination $EnvFile -Force
                Write-Info "空目录恢复：已预先恢复配置文件 $EnvFile"
            }
            $tomlSrc = Join-Path $pkgDir "config\pies.toml"
            if (Test-Path -LiteralPath $tomlSrc) {
                if (-not [string]::IsNullOrWhiteSpace($DeployConfig)) {
                    $parent = Split-Path -Parent $DeployConfig
                    if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
                    Copy-Item -LiteralPath $tomlSrc -Destination $DeployConfig -Force
                    Write-Info "空目录恢复：已恢复宿主机部署配置文件 $DeployConfig"
                } else {
                    Write-Warn "备份包包含 config/pies.toml，但未通过 -DeployConfig 指定宿主机恢复目标路径，已跳过覆盖"
                }
            }
        }

        $dbName = Read-EnvVar "PIES_DB_NAME" "pies"
        $dbUser = Read-EnvVar "PIES_DB_USER" "pies"
        Ensure-PostgresReady -DbUser $dbUser -DbName $dbName

        if (-not $SkipSafetyFlag) {
            $all = (Get-ComposeBaseArgs) + @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", $dbName, "-v", "ON_ERROR_STOP=1", "-Atc", "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")
            $tblOut = & docker @all
            if ($LASTEXITCODE -ne 0) {
                Stop-Fail "探测当前数据库表数量失败，已中止恢复以保护现有数据"
            }
            $tblCount = ($tblOut -join "`n").Trim()
            if ($tblCount -notmatch '^\d+$') {
                Stop-Fail "探测当前数据库表数量返回非法值：$tblCount"
            }
            if ([int]$tblCount -gt 0) {
                $ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
                $safetyPath = Join-Path (Join-Path $RepoDir "backups") "pre-restore-$ts.tar.gz"
                Write-Info "步骤 2/5：自动生成恢复前兜底快照 $safetyPath..."
                [void](Invoke-Backup -OutArg $safetyPath -KeepArg 0 -NoRestartFlag $true)
            }
        }

        Write-Info "步骤 3/5：停止应用层写入容器并在单事务内清库还原 PostgreSQL..."
        Stop-RunningServicesStrict @("web", "backend", "job_runner")
        Invoke-DC @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$dbName' AND pid <> pg_backend_pid();")

        # 合并清库 DDL 与 pg_restore 展开 SQL，通过单个 psql --single-transaction 事务原子执行
        $sqlPath = Join-Path $pkgDir "restore.sql"
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($sqlPath, "DROP SCHEMA IF EXISTS public CASCADE;`nCREATE SCHEMA public;`n", $utf8NoBom)
        Invoke-DCFileToFile -SubArgs @("exec", "-T", "postgres", "pg_restore", "--no-owner", "--no-acl", "-f", "-") -InFile (Join-Path $pkgDir "db.dump") -OutFile $sqlPath -Append $true
        Invoke-DCFileToStdin -SubArgs @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", $dbName, "--single-transaction", "-v", "ON_ERROR_STOP=1") -InFile $sqlPath

        if ($hadEnvBefore -and $RestoreEnvFlag) {
            $envSrc = Join-Path $pkgDir "config\.env"
            if (Test-Path -LiteralPath $envSrc) {
                Copy-Item -LiteralPath $envSrc -Destination $EnvFile -Force
                Write-Info "已按 -RestoreEnv 覆盖配置文件：$EnvFile"
                $dbName = Read-EnvVar "PIES_DB_NAME" "pies"
                $dbUser = Read-EnvVar "PIES_DB_USER" "pies"
            }
            $tomlSrc = Join-Path $pkgDir "config\pies.toml"
            if (Test-Path -LiteralPath $tomlSrc) {
                if (-not [string]::IsNullOrWhiteSpace($DeployConfig)) {
                    $parent = Split-Path -Parent $DeployConfig
                    if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
                    Copy-Item -LiteralPath $tomlSrc -Destination $DeployConfig -Force
                    Write-Info "已按 -RestoreEnv 覆盖宿主机部署配置文件：$DeployConfig"
                } else {
                    Write-Warn "备份包包含 config/pies.toml，但未通过 -DeployConfig 指定宿主机恢复目标路径，已跳过覆盖"
                }
            }
        }

        Write-Info "步骤 4/5：原子替换 /data/objects 并清理临时阶段与 Redis 缓存..."
        $swapCmd = 'set -eu; tmp_dir="/data/objects.restoring.$$"; prev_dir="/data/objects.prev.$$"; rm -rf "$tmp_dir" "$prev_dir"; mkdir -p "$tmp_dir"; tar -C "$tmp_dir" -xzf -; [ -d "$tmp_dir/objects" ] || { rm -rf "$tmp_dir"; exit 1; }; [ -d /data/objects ] && mv /data/objects "$prev_dir"; mv "$tmp_dir/objects" /data/objects; rm -rf "$tmp_dir" "$prev_dir"; [ -d /data/stages ] && find /data/stages -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true'
        Invoke-DCFileToStdin -SubArgs @("run", "--rm", "--no-deps", "-T", "--entrypoint", "sh", "backend", "-c", $swapCmd) -InFile (Join-Path $pkgDir "objects.tar.gz")

        if (Test-ServiceRunning "redis") {
            try { Invoke-DC @("exec", "-T", "redis", "redis-cli", "FLUSHALL") } catch {}
        }

        Write-Info "步骤 5/5：重新拉起全栈并等待 /api/readyz 就绪..."
        Invoke-DC @("up", "-d")
        if (-not (Wait-BackendReady 180)) {
            Stop-Fail "恢复后 backend 未在 180s 内就绪"
        }

        $missingImgs = @()
        foreach ($imgRef in (Get-ReadyPluginImages -DbUser $dbUser -DbName $dbName)) {
            & docker image inspect $imgRef 2>$null | Out-Null
            if ($LASTEXITCODE -ne 0) { $missingImgs += $imgRef }
        }
        if ($missingImgs.Count -gt 0) {
            Write-Warn "检测到 $($missingImgs.Count) 个已就绪插件镜像缺失（常见于跨机恢复）：$($missingImgs -join ', ')；请重新导入/重建对应插件后再提交计算任务"
        }

        Write-Ok "一致性恢复完成，应用已就绪"
    } finally {
        if (Test-Path -LiteralPath $workDir) {
            Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Invoke-Upgrade {
    $imageMode = Test-ImageDeployment
    if ($imageMode) {
        if (-not [string]::IsNullOrWhiteSpace($Branch)) {
            Stop-Fail "预构建镜像部署模式不支持 -Branch，请使用 -Tag <vX.Y.Z|latest>"
        }
        if ([string]::IsNullOrWhiteSpace($Tag)) {
            Stop-Fail "预构建镜像部署模式请指定目标标签，例如：-Tag v2.1.0"
        }
    } else {
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Stop-Fail "upgrade 需要 git 命令" }
    }

    $dbName = Read-EnvVar "PIES_DB_NAME" "pies"
    $dbUser = Read-EnvVar "PIES_DB_USER" "pies"
    Ensure-PostgresReady -DbUser $dbUser -DbName $dbName

    if ((-not $imageMode) -and (-not $AllowDirty)) {
        $dirty = (& git -C $RepoDir status --porcelain)
        if (-not [string]::IsNullOrWhiteSpace(($dirty -join ""))) {
            Stop-Fail "仓库工作区存在未提交改动，请先提交/暂存或传入 -AllowDirty"
        }
    }

    $nowUtc = (Get-Date).ToUniversalTime()
    $ts = $nowUtc.ToString("yyyyMMddTHHmmssZ")
    $tsTag = $nowUtc.ToString("yyyyMMddHHmmss")
    $prevVer = Get-PiesVersion
    $prevPiesVersion = Read-EnvVar "PIES_VERSION" "latest"
    $prevCommit = ""
    $prevRef = ""
    $imagePrefix = "ghcr.io/thermaleng"
    $targetBackendImg = ""

    if (-not $imageMode) {
        $prevCommit = (& git -C $RepoDir rev-parse HEAD).Trim()
        $prevRef = (& git -C $RepoDir symbolic-ref --short HEAD 2>$null)
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($prevRef)) { $prevRef = "detached" } else { $prevRef = $prevRef.Trim() }
    } else {
        Write-Info "预拉取目标版本镜像 ($Tag)..."
        $oldVerEnv = $env:PIES_VERSION
        try {
            $env:PIES_VERSION = $Tag
            Invoke-DC @("pull")
        } catch {
            Stop-Fail "预拉取目标版本镜像失败：$Tag（当前运行服务未受影响）：$($_.Exception.Message)"
        } finally {
            if ($null -eq $oldVerEnv) { Remove-Item Env:PIES_VERSION -ErrorAction SilentlyContinue } else { $env:PIES_VERSION = $oldVerEnv }
        }

        $imagePrefix = (Read-EnvVar "PIES_IMAGE_PREFIX" "ghcr.io/thermaleng").TrimEnd('/')
        $targetBackendImg = "${imagePrefix}/pies-backend:$Tag"
        $minUpgradeFrom = Get-ImageLabel $targetBackendImg "fun.maopao.pies.min-upgrade-from"
        if (-not [string]::IsNullOrWhiteSpace($minUpgradeFrom)) {
            $curSemver = $prevVer
            if ($curSemver -eq "unknown" -and -not [string]::IsNullOrWhiteSpace($prevPiesVersion)) {
                $prevImg = "${imagePrefix}/pies-backend:$prevPiesVersion"
                $curSemver = Get-ImageLabel $prevImg "org.opencontainers.image.version"
                if ([string]::IsNullOrWhiteSpace($curSemver)) {
                    $curSemver = Get-ImageLabel $prevImg "fun.maopao.pies.release-tag"
                }
                if ([string]::IsNullOrWhiteSpace($curSemver) -and ($prevPiesVersion -match '^v?\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?$')) {
                    $curSemver = $prevPiesVersion
                }
            }
            $normCur = ($curSemver -replace '^v', '') -replace '-.*$', ''
            if ($normCur -notmatch '^\d+\.\d+\.\d+$') {
                Stop-Fail "无法识别当前运行版本（请先启动 backend 或在 .env 中锁定 PIES_VERSION），无法校验目标版本最低前置版本 ($minUpgradeFrom)。"
            }
            if (Test-SemverLt $curSemver $minUpgradeFrom) {
                Stop-Fail "当前运行版本 ($curSemver) 低于目标版本 ($Tag) 要求的最低前置版本 ($minUpgradeFrom)，禁止跨版本直跳；请先升级至 $minUpgradeFrom 后再继续升级。"
            }
        }
    }

    $imgBackend = Get-ServiceImageInfo "backend"
    $imgWeb = Get-ServiceImageInfo "web"
    $imgJr = Get-ServiceImageInfo "job_runner"
    $rbBackend = ""
    if ($imgBackend.id) {
        $rbBackend = "pies-rollback-backend:$tsTag"
        & docker tag $imgBackend.id $rbBackend
        if ($LASTEXITCODE -ne 0) { Stop-Fail "打标 backend 回滚镜像失败：$rbBackend" }
    }
    $rbWeb = ""
    if ($imgWeb.id) {
        $rbWeb = "pies-rollback-web:$tsTag"
        & docker tag $imgWeb.id $rbWeb
        if ($LASTEXITCODE -ne 0) { Stop-Fail "打标 web 回滚镜像失败：$rbWeb" }
    }
    $rbJr = ""
    if ($imgJr.id) {
        $rbJr = "pies-rollback-job-runner:$tsTag"
        & docker tag $imgJr.id $rbJr
        if ($LASTEXITCODE -ne 0) { Stop-Fail "打标 job_runner 回滚镜像失败：$rbJr" }
    }

    $rbPlugins = @()
    $pIdx = 0
    foreach ($pImg in (Get-ReadyPluginImages -DbUser $dbUser -DbName $dbName)) {
        & docker image inspect $pImg 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            $pIdx += 1
            $pTag = "pies-rollback-plugin-$pIdx`:$tsTag"
            & docker tag $pImg $pTag
            if ($LASTEXITCODE -ne 0) { Stop-Fail "打标插件回滚镜像失败：$pImg -> $pTag" }
            $rbPlugins += [ordered]@{ original = $pImg; tag = $pTag }
        }
    }
    Write-Info "已保留应用镜像与 $pIdx 个插件回滚镜像标签"

    $preBackup = Join-Path (Join-Path $RepoDir "backups") "pre-upgrade-$ts-$prevVer.tar.gz"
    Write-Info "升级前停写并创建一致性快照（切换期间保持写入冻结）：$preBackup"
    [void](Invoke-Backup -OutArg $preBackup -KeepArg 0 -NoRestartFlag $true)

    $stateDir = Join-Path (Join-Path $RepoDir "backups") "state"
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
    $statePath = Join-Path $stateDir "last-upgrade.json"
    $state = [ordered]@{
        schema                 = "ies.ops-upgrade-state"
        schema_version         = "1.0.0"
        mode                   = if ($imageMode) { "image" } else { "source" }
        recorded_at            = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        prev_version           = $prevVer
        prev_pies_version      = $prevPiesVersion
        prev_git_ref           = $prevRef
        prev_git_commit        = $prevCommit
        pre_upgrade_backup     = $preBackup
        target_tag             = $Tag
        target_branch          = $Branch
        rollback_images        = [ordered]@{
            backend    = [ordered]@{ original = $imgBackend.name; tag = $rbBackend }
            web        = [ordered]@{ original = $imgWeb.name; tag = $rbWeb }
            job_runner = [ordered]@{ original = $imgJr.name; tag = $rbJr }
        }
        rollback_plugin_images = @($rbPlugins)
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 10), $utf8NoBom)

    $upgradeOk = $true
    try {
        if ($imageMode) {
            $targetPinned = $Tag
            if ($Tag -eq "latest" -and -not [string]::IsNullOrWhiteSpace($targetBackendImg)) {
                $detectedTag = Get-ImageLabel $targetBackendImg "fun.maopao.pies.release-tag"
                if (-not [string]::IsNullOrWhiteSpace($detectedTag) -and ($detectedTag -match '^v\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?$')) {
                    if (-not [string]::IsNullOrWhiteSpace($imagePrefix)) {
                        foreach ($svcImg in @("pies-backend", "pies-web", "pies-job-runner", "pies-plugin-base")) {
                            & docker tag "$($imagePrefix.TrimEnd('/'))/${svcImg}:latest" "$($imagePrefix.TrimEnd('/'))/${svcImg}:${detectedTag}" 2>$null | Out-Null
                        }
                    }
                    $targetPinned = $detectedTag
                }
            }
            Upsert-EnvVar "PIES_VERSION" $targetPinned
            Write-Info "切换 PIES_VERSION=$targetPinned 并重启目标版本容器栈..."
            $oldVerSwitch = $env:PIES_VERSION
            try {
                $env:PIES_VERSION = $targetPinned
                Invoke-DC @("up", "-d", "--remove-orphans")
                if (-not (Wait-BackendReady 240)) { $upgradeOk = $false }
            } finally {
                if ($null -eq $oldVerSwitch) { Remove-Item Env:PIES_VERSION -ErrorAction SilentlyContinue } else { $env:PIES_VERSION = $oldVerSwitch }
            }
        } else {
            if (-not [string]::IsNullOrWhiteSpace($Tag)) {
                Write-Info "拉取并切换至发布标签 $Tag..."
                & git -C $RepoDir fetch --tags origin
                if ($LASTEXITCODE -ne 0) { throw "git fetch tags failed" }
                & git -C $RepoDir checkout "tags/$Tag"
                if ($LASTEXITCODE -ne 0) { throw "git checkout tags/$Tag failed" }
            } elseif (-not [string]::IsNullOrWhiteSpace($Branch)) {
                Write-Info "拉取并切换至分支 $Branch..."
                & git -C $RepoDir fetch origin $Branch
                if ($LASTEXITCODE -ne 0) { throw "git fetch origin $Branch failed" }
                & git -C $RepoDir checkout $Branch
                if ($LASTEXITCODE -ne 0) { throw "git checkout $Branch failed" }
                & git -C $RepoDir pull --ff-only origin $Branch
                if ($LASTEXITCODE -ne 0) { throw "git pull --ff-only origin $Branch failed" }
            }

            Write-Info "重建并启动目标版本容器栈..."
            Invoke-DC @("up", "-d", "--build")
            if (-not (Wait-BackendReady 240)) { $upgradeOk = $false }
        }
    } catch {
        Write-Warn "升级过程出错：$($_.Exception.Message)"
        $upgradeOk = $false
    }

    if (-not $upgradeOk) {
        if ($AutoRollback) {
            Write-Warn "升级失败，按 -AutoRollback 自动回滚至升级前状态（切换期间无新写入丢失）..."
            Invoke-Rollback -ExplicitArchive $preBackup -YesFlag $true
            Stop-Fail "升级失败并已自动回滚至升级前状态 ($prevVer)"
        }
        Stop-Fail "升级失败（写入面已保持暂停或未就绪）；请执行一键回滚：powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback -Yes"
    }

    $newVer = Get-PiesVersion
    Write-Ok "升级完成：$prevVer -> $newVer（升级前快照保留于 $preBackup）"
}

function Invoke-Rollback([string]$ExplicitArchive, [bool]$YesFlag) {
    $statePath = Join-Path (Join-Path (Join-Path $RepoDir "backups") "state") "last-upgrade.json"
    $state = $null
    if (Test-Path -LiteralPath $statePath) {
        $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    $targetArchive = if (-not [string]::IsNullOrWhiteSpace($ExplicitArchive)) {
        $ExplicitArchive
    } elseif ($null -ne $state) {
        [string]$state.pre_upgrade_backup
    } else {
        ""
    }
    if ([string]::IsNullOrWhiteSpace($targetArchive) -or -not (Test-Path -LiteralPath $targetArchive)) {
        Stop-Fail "未找到可用的回滚备份包（请传入 -Archive 或先通过 upgrade 生成状态）"
    }

    $prevCommit = if ($null -ne $state) { [string]$state.prev_git_commit } else { "" }
    $prevRef = if ($null -ne $state) { [string]$state.prev_git_ref } else { "" }
    $stateMode = if ($null -ne $state -and $null -ne $state.mode) { [string]$state.mode } else { "" }
    $prevPiesVersion = if ($null -ne $state -and $null -ne $state.prev_pies_version) { [string]$state.prev_pies_version } else { "" }
    $rollbackImageMode = ($stateMode -eq "image") -or (Test-ImageDeployment)

    if (-not $YesFlag) {
        $targetDesc = if ($rollbackImageMode -and -not [string]::IsNullOrWhiteSpace($prevPiesVersion)) { "PIES_VERSION=$prevPiesVersion" } else { $prevCommit }
        $ans = Read-Host "即将回滚至快照 $targetArchive（目标：$targetDesc），是否继续？[y/N]"
        if ($ans -notin @("y", "Y", "yes")) { Stop-Fail "用户取消回滚" }
    }

    $oldVerRollback = $env:PIES_VERSION
    try {
        if ($rollbackImageMode) {
            if (-not [string]::IsNullOrWhiteSpace($prevPiesVersion)) {
                Write-Info "恢复 .env 中 PIES_VERSION=$prevPiesVersion..."
                Upsert-EnvVar "PIES_VERSION" $prevPiesVersion
                $env:PIES_VERSION = $prevPiesVersion
            }
        } elseif (-not [string]::IsNullOrWhiteSpace($prevCommit) -and (Get-Command git -ErrorAction SilentlyContinue)) {
            Write-Info "切回升级前代码版本 ($prevRef @ $($prevCommit.Substring(0, [Math]::Min(8, $prevCommit.Length))))..."
            $refSha = if ($prevRef -and $prevRef -ne "detached") { (& git -C $RepoDir rev-parse --verify "refs/heads/$prevRef" 2>$null) } else { "" }
            if ($refSha -and $refSha.Trim() -eq $prevCommit) {
                & git -C $RepoDir checkout $prevRef 2>$null
            } else {
                & git -C $RepoDir checkout --detach $prevCommit
            }
        }

        $reusedAll = $true
        if ($null -ne $state -and $null -ne $state.rollback_images) {
            foreach ($svc in @("backend", "web", "job_runner")) {
                $entry = $state.rollback_images.$svc
                if ($null -ne $entry -and $entry.tag -and $entry.original) {
                    & docker image inspect $entry.tag 2>$null | Out-Null
                    if ($LASTEXITCODE -eq 0) {
                        & docker tag $entry.tag $entry.original
                        if ($LASTEXITCODE -ne 0) { Stop-Fail "还原 $svc 回滚镜像标签失败：$($entry.tag) -> $($entry.original)" }
                    } else {
                        $reusedAll = $false
                    }
                } else {
                    $reusedAll = $false
                }
            }
        } else {
            $reusedAll = $false
        }

        $restoredPlugins = 0
        if ($null -ne $state -and $null -ne $state.rollback_plugin_images) {
            foreach ($p in $state.rollback_plugin_images) {
                if ($p.tag -and $p.original) {
                    & docker image inspect $p.tag 2>$null | Out-Null
                    if ($LASTEXITCODE -eq 0) {
                        & docker tag $p.tag $p.original
                        if ($LASTEXITCODE -ne 0) { Stop-Fail "还原插件回滚镜像标签失败：$($p.tag) -> $($p.original)" }
                        $restoredPlugins += 1
                    }
                }
            }
        }

        if ($reusedAll) {
            Write-Info "已复用本地保留的升级前应用镜像与 $restoredPlugins 个插件镜像，跳过重编译"
        } elseif ($rollbackImageMode) {
            Write-Info "本地回滚应用镜像不完整，正在按 PIES_VERSION=$prevPiesVersion 重新拉取镜像（已还原 $restoredPlugins 个插件镜像）..."
            Invoke-DC @("pull")
        } else {
            Write-Info "本地回滚应用镜像不完整，正在按回退后代码重新构建镜像（已还原 $restoredPlugins 个插件镜像）..."
            Invoke-DC @("build")
        }

        Invoke-Restore -ArchivePath $targetArchive -YesFlag $true -SkipSafetyFlag $true -RestoreEnvFlag $false
        $restoredVer = Get-PiesVersion
        Write-Ok "回滚完成，当前运行版本：$restoredVer"
    } finally {
        if ($null -eq $oldVerRollback) { Remove-Item Env:PIES_VERSION -ErrorAction SilentlyContinue } else { $env:PIES_VERSION = $oldVerRollback }
    }
}

switch ($Command) {
    "backup"   { [void](Invoke-Backup -OutArg $Out -KeepArg $Keep -NoRestartFlag ([bool]$NoRestart)) }
    "verify"   { if ([string]::IsNullOrWhiteSpace($Archive)) { Stop-Fail "verify 需要指定 -Archive" }; [void](Invoke-Verify -ArchivePath $Archive -KeepWorkDir $false) }
    "restore"  { if ([string]::IsNullOrWhiteSpace($Archive)) { Stop-Fail "restore 需要指定 -Archive" }; Invoke-Restore -ArchivePath $Archive -YesFlag ([bool]$Yes) -SkipSafetyFlag ([bool]$SkipSafetyBackup) -RestoreEnvFlag ([bool]$RestoreEnv) }
    "upgrade"  { Invoke-Upgrade }
    "rollback" { Invoke-Rollback -ExplicitArchive $Archive -YesFlag ([bool]$Yes) }
}
