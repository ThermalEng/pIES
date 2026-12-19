# pIES Windows 单机一键一致性备份、校验、恢复、升级与回滚运维工具
#
# 设计原则：
# - 兼容 Windows PowerShell 5.1 与 PowerShell 7+（本文件严格保持 UTF-8 BOM + CRLF）。
# - 宿主机零 Python / psql 客户端依赖，仅依赖 Docker Desktop（Docker Compose v2）与系统内置 tar.exe。
# - backup / restore 期间短停 web + backend 写入面，确保 PostgreSQL 与 /data/objects 强一致，
#   异常退出在 finally 中自动恢复服务。
# - 备份包格式：ies.ops-backup@1.0.0（与 scripts/pies-ops.sh 100% 跨平台互通）。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 backup   [-Out .\backups] [-Keep 7]
#   powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 verify   -Archive .\backups\pies-backup-....tar.gz
#   powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 restore  -Archive .\backups\pies-backup-....tar.gz [-Yes] [-SkipSafetyBackup] [-RestoreEnv]
#   powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade  [-Tag v2.0.0 | -Branch master] [-AllowDirty] [-AutoRollback]
#   powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback [-Archive .\backups\...] [-Yes]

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
           短停 web+backend，生成强一致备份包（PostgreSQL + /data/objects + 配置 + SHA-256 清单）并自动拉起服务

  verify   -Archive <备份包.tar.gz>
           只读校验伴生 .sha256、manifest.json 逐文件摘要与 pg_restore --list 可读性

  restore  -Archive <备份包.tar.gz> [-Yes] [-SkipSafetyBackup] [-RestoreEnv]
           校验后自动打 pre-restore 兜底备份，单事务还原 PostgreSQL 与原子替换 /data/objects，清理缓存并拉起全栈

  upgrade  [-Tag <标签> | -Branch <分支>] [-AllowDirty] [-AutoRollback]
           标记旧镜像为 pies-rollback-*，自动备份并记录 last-upgrade.json，切代码重建并验证 /api/readyz

  rollback [-Archive <备份包.tar.gz>] [-Yes]
           默认读取最近一次 upgrade 记录，优先复用本地 pies-rollback-* 旧镜像秒级回切并恢复升级前快照

通用选项：
  -RepoDir <路径>           指定 pIES 仓库目录（默认脚本上级目录）
  -ComposeProject <项目名>  指定 Docker Compose 项目名（默认使用 docker-compose.yml 的 name: pies）
  -ComposeFile <文件[]>     指定 Compose 文件（默认 <RepoDir>\docker-compose.yml）
  -EnvFile <文件>           指定 .env 文件路径（默认 <RepoDir>\.env）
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

function Invoke-DCBinaryToFile {
    param(
        [string[]]$SubArgs,
        [string]$OutFile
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
    $fs = [System.IO.File]::Create($OutFile)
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
    return "unknown"
}

function Ensure-PostgresReady([string]$DbUser, [string]$DbName) {
    $cid = Invoke-DCOutput @("ps", "-q", "postgres")
    if ([string]::IsNullOrWhiteSpace($cid)) {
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

    $wasWebRunning = -not [string]::IsNullOrWhiteSpace((Invoke-DCOutput @("ps", "-q", "--status", "running", "web")))
    $wasBackendRunning = -not [string]::IsNullOrWhiteSpace((Invoke-DCOutput @("ps", "-q", "--status", "running", "backend")))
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
            Invoke-DC @("stop", "web", "backend")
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
        $deployCfg = Read-EnvVar "PIES_DEPLOY_CONFIG_FILE" ""
        if (-not [string]::IsNullOrWhiteSpace($deployCfg) -and (Test-Path -LiteralPath $deployCfg)) {
            Copy-Item -LiteralPath $deployCfg -Destination (Join-Path $cfgDir "pies.toml") -Force
            $relFiles.Add("config/pies.toml")
        }

        $filesMap = [ordered]@{}
        foreach ($rel in $relFiles) {
            $fp = Join-Path $pkgDir ($rel -replace "/", "\")
            $filesMap[$rel] = [ordered]@{
                sha256     = Get-Sha256Hex $fp
                size_bytes = [int64](Get-Item -LiteralPath $fp).Length
            }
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
            files             = $filesMap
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

function Invoke-Verify([string]$ArchivePath) {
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
        foreach ($prop in $manifest.files.PSObject.Properties) {
            $rel = $prop.Name
            $meta = $prop.Value
            $fp = Join-Path $pkgDir ($rel -replace "/", "\")
            if (-not (Test-Path -LiteralPath $fp)) { Stop-Fail "清单声明的文件缺失：$rel" }
            $h = Get-Sha256Hex $fp
            $sz = [int64](Get-Item -LiteralPath $fp).Length
            if ($h -ne $meta.sha256 -or $sz -ne [int64]$meta.size_bytes) {
                Stop-Fail "文件校验和不匹配：$rel"
            }
        }

        $objTar = Join-Path $pkgDir "objects.tar.gz"
        & tar -tzf $objTar >$null
        if ($LASTEXITCODE -ne 0) { Stop-Fail "objects.tar.gz 归档损坏" }

        $dumpPath = Join-Path $pkgDir "db.dump"
        $pgRunning = -not [string]::IsNullOrWhiteSpace((Invoke-DCOutput @("ps", "-q", "--status", "running", "postgres")))
        if ($pgRunning) {
            Invoke-DCFileToStdin -SubArgs @("exec", "-T", "postgres", "pg_restore", "--list") -InFile $dumpPath
        } else {
            Invoke-DCFileToStdin -SubArgs @("run", "--rm", "--no-deps", "-T", "--entrypoint", "pg_restore", "postgres", "--list") -InFile $dumpPath
        }
        Write-Ok "备份包校验通过：$ArchivePath"
    } finally {
        if (Test-Path -LiteralPath $workDir) {
            Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Invoke-Restore([string]$ArchivePath, [bool]$YesFlag, [bool]$SkipSafetyFlag, [bool]$RestoreEnvFlag) {
    if (-not (Test-Path -LiteralPath $ArchivePath)) {
        Stop-Fail "备份包不存在：$ArchivePath"
    }
    $dbName = Read-EnvVar "PIES_DB_NAME" "pies"
    $dbUser = Read-EnvVar "PIES_DB_USER" "pies"

    Write-Info "步骤 1/5：预校验备份包完整性..."
    Invoke-Verify $ArchivePath

    if (-not $YesFlag) {
        $ans = Read-Host "即将用 $ArchivePath 覆盖当前 PostgreSQL 数据库与 /data/objects，是否继续？[y/N]"
        if ($ans -notin @("y", "Y", "yes")) { Stop-Fail "用户取消恢复操作" }
    }

    Ensure-PostgresReady -DbUser $dbUser -DbName $dbName

    if (-not $SkipSafetyFlag) {
        $tblCount = Invoke-DCOutput @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", $dbName, "-Atc", "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")
        if ($tblCount -match '^\d+$' -and [int]$tblCount -gt 0) {
            $ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
            $safetyPath = Join-Path (Join-Path $RepoDir "backups") "pre-restore-$ts.tar.gz"
            Write-Info "步骤 2/5：自动生成恢复前兜底快照 $safetyPath..."
            [void](Invoke-Backup -OutArg $safetyPath -KeepArg 0 -NoRestartFlag $true)
        }
    }

    $workDir = New-TempWorkDir
    try {
        & tar -xzf $ArchivePath -C $workDir
        if ($LASTEXITCODE -ne 0) { Stop-Fail "解压备份包失败" }
        $pkgDir = Join-Path $workDir "pies-backup"

        Write-Info "步骤 3/5：停止应用层写入容器并单事务还原 PostgreSQL..."
        Invoke-DC @("stop", "web", "backend", "job_runner")
        Invoke-DC @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$dbName' AND pid <> pg_backend_pid();")
        Invoke-DC @("exec", "-T", "postgres", "psql", "-U", $dbUser, "-d", $dbName, "-v", "ON_ERROR_STOP=1", "-c", "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
        Invoke-DCFileToStdin -SubArgs @("exec", "-T", "postgres", "pg_restore", "-U", $dbUser, "-d", $dbName, "--no-owner", "--no-acl", "--single-transaction") -InFile (Join-Path $pkgDir "db.dump")

        Write-Info "步骤 4/5：原子替换 /data/objects 并清理临时阶段与 Redis 缓存..."
        $swapCmd = 'set -eu; tmp_dir="/data/objects.restoring.$$"; prev_dir="/data/objects.prev.$$"; rm -rf "$tmp_dir" "$prev_dir"; mkdir -p "$tmp_dir"; tar -C "$tmp_dir" -xzf -; [ -d "$tmp_dir/objects" ] || { rm -rf "$tmp_dir"; exit 1; }; [ -d /data/objects ] && mv /data/objects "$prev_dir"; mv "$tmp_dir/objects" /data/objects; rm -rf "$tmp_dir" "$prev_dir"; [ -d /data/stages ] && find /data/stages -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true'
        Invoke-DCFileToStdin -SubArgs @("run", "--rm", "--no-deps", "-T", "--entrypoint", "sh", "backend", "-c", $swapCmd) -InFile (Join-Path $pkgDir "objects.tar.gz")

        if (-not [string]::IsNullOrWhiteSpace((Invoke-DCOutput @("ps", "-q", "--status", "running", "redis")))) {
            try { Invoke-DC @("exec", "-T", "redis", "redis-cli", "FLUSHALL") } catch {}
        }

        if ($RestoreEnvFlag -or -not (Test-Path -LiteralPath $EnvFile)) {
            $envSrc = Join-Path $pkgDir "config\.env"
            if (Test-Path -LiteralPath $envSrc) {
                Copy-Item -LiteralPath $envSrc -Destination $EnvFile -Force
                Write-Info "已恢复配置文件：$EnvFile"
            }
            $tomlSrc = Join-Path $pkgDir "config\pies.toml"
            if (Test-Path -LiteralPath $tomlSrc) {
                $deployCfg = Read-EnvVar "PIES_DEPLOY_CONFIG_FILE" ""
                if (-not [string]::IsNullOrWhiteSpace($deployCfg)) {
                    $parent = Split-Path -Parent $deployCfg
                    if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
                    Copy-Item -LiteralPath $tomlSrc -Destination $deployCfg -Force
                    Write-Info "已恢复部署配置文件：$deployCfg"
                }
            }
        }

        Write-Info "步骤 5/5：重新拉起全栈并等待 /api/readyz 就绪..."
        Invoke-DC @("up", "-d")
        if (-not (Wait-BackendReady 180)) {
            Stop-Fail "恢复后 backend 未在 180s 内就绪"
        }
        Write-Ok "一致性恢复完成，应用已就绪"
    } finally {
        if (Test-Path -LiteralPath $workDir) {
            Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Invoke-Upgrade {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Stop-Fail "upgrade 需要 git 命令" }
    if (-not $AllowDirty) {
        $dirty = (& git -C $RepoDir status --porcelain)
        if (-not [string]::IsNullOrWhiteSpace(($dirty -join ""))) {
            Stop-Fail "仓库工作区存在未提交改动，请先提交/暂存或传入 -AllowDirty"
        }
    }

    $ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
    $prevVer = Get-PiesVersion
    $prevCommit = (& git -C $RepoDir rev-parse HEAD).Trim()
    $prevRef = (& git -C $RepoDir symbolic-ref --short HEAD 2>$null)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($prevRef)) { $prevRef = "detached" } else { $prevRef = $prevRef.Trim() }

    $imgBackend = Get-ServiceImageInfo "backend"
    $imgWeb = Get-ServiceImageInfo "web"
    $imgJr = Get-ServiceImageInfo "job_runner"
    $rbBackend = if ($imgBackend.id) { $t = "pies-rollback-$ts-backend:local"; & docker tag $imgBackend.id $t; $t } else { "" }
    $rbWeb     = if ($imgWeb.id)     { $t = "pies-rollback-$ts-web:local";     & docker tag $imgWeb.id $t;     $t } else { "" }
    $rbJr      = if ($imgJr.id)      { $t = "pies-rollback-$ts-job_runner:local"; & docker tag $imgJr.id $t;   $t } else { "" }

    $preBackup = Join-Path (Join-Path $RepoDir "backups") "pre-upgrade-$ts-$prevVer.tar.gz"
    Write-Info "升级前自动创建一致性快照：$preBackup"
    [void](Invoke-Backup -OutArg $preBackup -KeepArg 0 -NoRestartFlag $false)

    $stateDir = Join-Path (Join-Path $RepoDir "backups") "state"
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
    $statePath = Join-Path $stateDir "last-upgrade.json"
    $state = [ordered]@{
        schema             = "ies.ops-upgrade-state"
        schema_version     = "1.0.0"
        recorded_at        = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        prev_version       = $prevVer
        prev_git_ref       = $prevRef
        prev_git_commit    = $prevCommit
        pre_upgrade_backup = $preBackup
        target_tag         = $Tag
        target_branch      = $Branch
        rollback_images    = [ordered]@{
            backend    = [ordered]@{ original = $imgBackend.name; tag = $rbBackend }
            web        = [ordered]@{ original = $imgWeb.name; tag = $rbWeb }
            job_runner = [ordered]@{ original = $imgJr.name; tag = $rbJr }
        }
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Depth 10), $utf8NoBom)

    if (-not [string]::IsNullOrWhiteSpace($Tag)) {
        Write-Info "拉取并切换至发布标签 $Tag..."
        & git -C $RepoDir fetch --tags origin 2>$null
        & git -C $RepoDir checkout "tags/$Tag"
        if ($LASTEXITCODE -ne 0) { Stop-Fail "切换标签 $Tag 失败" }
    } elseif (-not [string]::IsNullOrWhiteSpace($Branch)) {
        Write-Info "拉取并切换至分支 $Branch..."
        & git -C $RepoDir fetch origin $Branch 2>$null
        & git -C $RepoDir checkout $Branch
        if ($LASTEXITCODE -ne 0) { Stop-Fail "切换分支 $Branch 失败" }
        & git -C $RepoDir pull --ff-only origin $Branch 2>$null
    }

    $upgradeOk = $true
    try {
        Write-Info "重建并启动目标版本容器栈..."
        Invoke-DC @("up", "-d", "--build")
        if (-not (Wait-BackendReady 240)) { $upgradeOk = $false }
    } catch {
        $upgradeOk = $false
    }

    if (-not $upgradeOk) {
        if ($AutoRollback) {
            Write-Warn "升级构建或就绪验收失败，按 -AutoRollback 自动执行回滚..."
            Invoke-Rollback -ExplicitArchive $preBackup -YesFlag $true
            Stop-Fail "升级失败并已自动回滚至升级前状态 ($prevVer)"
        }
        Stop-Fail "升级失败！可执行一键回滚：powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback -Yes"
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

    if (-not $YesFlag) {
        $ans = Read-Host "即将回滚至快照 $targetArchive（代码目标：$prevCommit），是否继续？[y/N]"
        if ($ans -notin @("y", "Y", "yes")) { Stop-Fail "用户取消回滚" }
    }

    if (-not [string]::IsNullOrWhiteSpace($prevCommit) -and (Get-Command git -ErrorAction SilentlyContinue)) {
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

    if ($reusedAll) {
        Write-Info "已复用本地保留的升级前镜像，跳过重编译"
    } else {
        Write-Info "本地回滚镜像不完整，正在按回退后代码重新构建镜像..."
        Invoke-DC @("build")
    }

    Invoke-Restore -ArchivePath $targetArchive -YesFlag $true -SkipSafetyFlag $true -RestoreEnvFlag $false
    $restoredVer = Get-PiesVersion
    Write-Ok "回滚完成，当前运行版本：$restoredVer"
}

switch ($Command) {
    "backup"   { [void](Invoke-Backup -OutArg $Out -KeepArg $Keep -NoRestartFlag ([bool]$NoRestart)) }
    "verify"   { if ([string]::IsNullOrWhiteSpace($Archive)) { Stop-Fail "verify 需要指定 -Archive" }; Invoke-Verify $Archive }
    "restore"  { if ([string]::IsNullOrWhiteSpace($Archive)) { Stop-Fail "restore 需要指定 -Archive" }; Invoke-Restore -ArchivePath $Archive -YesFlag ([bool]$Yes) -SkipSafetyFlag ([bool]$SkipSafetyBackup) -RestoreEnvFlag ([bool]$RestoreEnv) }
    "upgrade"  { Invoke-Upgrade }
    "rollback" { Invoke-Rollback -ExplicitArchive $Archive -YesFlag ([bool]$Yes) }
}
