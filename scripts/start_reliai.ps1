[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [switch]$NoBuild,
    [switch]$SkipJobs,
    [int]$WaitTimeoutSeconds = 240
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location $RepoRoot

function Invoke-Docker {
    param([string[]]$DockerArgs)
    $ctx = if ($env:RELIAI_DOCKER_CONTEXT) { $env:RELIAI_DOCKER_CONTEXT.Trim() } else { '' }
    if ($ctx) {
        & docker --context $ctx @DockerArgs | Out-Host
    } else {
        & docker @DockerArgs | Out-Host
    }
    return [int]$LASTEXITCODE
}

function Test-DockerReady {
    $ctx = if ($env:RELIAI_DOCKER_CONTEXT) { $env:RELIAI_DOCKER_CONTEXT.Trim() } else { '' }
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($ctx) {
            & docker --context $ctx info --format '{{.ServerVersion}}' 2>$null | Out-Null
        } else {
            & docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
        }
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

try {
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host '  ReliAI - Complete Stack One-Click Launcher' -ForegroundColor Cyan
    Write-Host '============================================================' -ForegroundColor Cyan
    Write-Host ''

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        $fallbackBins = @(
            (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin'),
            'C:\Program Files\Docker\Docker\resources\bin'
        ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
        $env:Path = (@($env:Path, $userPath, $machinePath) + $fallbackBins) -join ';'
    }

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host '[ERROR] Docker is not installed or not on PATH.' -ForegroundColor Red
        Write-Host ''
        Write-Host 'To run the complete ReliAI stack with one click:' -ForegroundColor Yellow
        Write-Host '  1. Install Docker Desktop for Windows (enable WSL 2 backend):'
        Write-Host '     https://www.docker.com/products/docker-desktop/'
        Write-Host '  2. Start Docker Desktop once, then double-click Start-ReliAI.bat.'
        exit 1
    }

    if (-not (Test-DockerReady)) {
        $desktopExe = @(
            (Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\Docker Desktop.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Docker\Docker\Docker Desktop.exe'),
            'C:\Program Files\Docker\Docker\Docker Desktop.exe'
        ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
        if ($desktopExe) {
            Write-Host '[INFO] Docker Engine is not running yet. Launching Docker Desktop...' -ForegroundColor Yellow
            Start-Process -FilePath $desktopExe | Out-Null
            $deadline = (Get-Date).AddSeconds(90)
            while ((Get-Date) -lt $deadline) {
                Start-Sleep -Seconds 3
                if (Test-DockerReady) { break }
            }
        }
        if (-not (Test-DockerReady)) {
            Write-Host '[ERROR] Docker Engine did not become ready. Open Docker Desktop and retry.' -ForegroundColor Red
            exit 1
        }
    }

    if (Test-Path -LiteralPath '.env' -PathType Container) {
        if ((Get-ChildItem -LiteralPath '.env' -Force).Count -eq 0) {
            Remove-Item -LiteralPath '.env'
        } else {
            Write-Host '[ERROR] ".env" is a non-empty directory (created by Docker mount). Remove it and retry.' -ForegroundColor Red
            exit 1
        }
    }
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        Write-Host '[INFO] Creating .env from .env.example...' -ForegroundColor Yellow
        Copy-Item -LiteralPath '.env.example' -Destination '.env'
    }

    $envContent = Get-Content -LiteralPath '.env' -Raw
    if ($envContent -match '(?m)^LLM_API_KEY\s*=\s*(?:your_api_key_here|)\s*$') {
        Write-Host '[NOTE] LLM_API_KEY is still the placeholder in .env.' -ForegroundColor DarkYellow
        Write-Host '       Offline baseline and Mock provider work without an API key.'
        Write-Host '       Set LLM_API_KEY in .env anytime for live Gemini diagnosis.'
    }

    $profileArgs = @('compose')
    if (-not $SkipJobs) {
        $profileArgs += @('--profile', 'jobs')
    }

    if (-not $NoBuild) {
        Write-Host ''
        Write-Host '[INFO] Building ReliAI container images...' -ForegroundColor Cyan
        $buildCode = Invoke-Docker -DockerArgs ($profileArgs + @('build'))
        if ($buildCode -ne 0) {
            Write-Host ''
            Write-Host '[ERROR] Docker Compose image build failed.' -ForegroundColor Red
            exit $buildCode
        }
    }

    $composeArgs = $profileArgs + @('up', '-d', '--wait', '--wait-timeout', [string]$WaitTimeoutSeconds)

    Write-Host ''
    Write-Host '[INFO] Starting all ReliAI containers and waiting for health checks...' -ForegroundColor Cyan
    $code = Invoke-Docker -DockerArgs $composeArgs
    if ($code -ne 0) {
        Write-Host ''
        Write-Host '[ERROR] Docker Compose failed to start cleanly. Recent backend/postgres logs:' -ForegroundColor Red
        $null = Invoke-Docker -DockerArgs @('compose', 'logs', '--tail', '60', 'backend', 'postgres', 'frontend')
        exit $code
    }

    # If .env was modified after the running backend container started, recreate backend so Settings reload.
    try {
        $backendStarted = (& docker inspect -f '{{.State.StartedAt}}' reliai-main-backend-1 2>$null)
        if ($LASTEXITCODE -eq 0 -and $backendStarted) {
            $startedUtc = [DateTimeOffset]::Parse($backendStarted.Trim()).UtcDateTime
            $envModifiedUtc = (Get-Item -LiteralPath '.env').LastWriteTimeUtc
            if ($envModifiedUtc -gt $startedUtc) {
                Write-Host '[INFO] .env is newer than running backend; restarting backend to reload settings...' -ForegroundColor Cyan
                $null = Invoke-Docker -DockerArgs @('compose', 'restart', 'backend')
            }
        }
    } catch {
    }

    Write-Host '[INFO] Waiting for backend database health check (http://localhost:8001/health/db)...'
    $healthOk = $false
    $healthDeadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $healthDeadline) {
        try {
            $resp = Invoke-RestMethod -Uri 'http://localhost:8001/health/db' -TimeoutSec 4
            if ($resp.status -eq 'ok') {
                $healthOk = $true
                break
            }
        } catch {
            Start-Sleep -Seconds 2
        }
    }
    if (-not $healthOk) {
        Write-Host '[WARN] /health/db did not respond within 60s; check logs with: docker compose logs backend' -ForegroundColor Yellow
    }

    $null = Invoke-Docker -DockerArgs @('compose', 'ps')

    Write-Host ''
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host '  ReliAI is up and running!' -ForegroundColor Green
    Write-Host '============================================================' -ForegroundColor Green
    Write-Host '  Workbench UI   : http://localhost:5173'
    Write-Host '  API Docs       : http://localhost:8001/docs'
    Write-Host '  Prometheus     : http://localhost:9090'
    Write-Host '  Order / Gateway: http://localhost:8082  /  http://localhost:8080'
    Write-Host ''
    Write-Host '  Engineer Login : engineer@reliai.local'
    Write-Host '  Password       : EngineerLocal123!  (from .env)'
    Write-Host ''
    Write-Host '  Stop Stack     : Double-click Stop-ReliAI.bat'
    Write-Host '============================================================' -ForegroundColor Green

    if (-not $NoBrowser) {
        $feDeadline = (Get-Date).AddSeconds(30)
        while ((Get-Date) -lt $feDeadline) {
            try {
                $r = Invoke-WebRequest -Uri 'http://localhost:5173/' -UseBasicParsing -TimeoutSec 2
                if ($r.StatusCode -eq 200) { break }
            } catch {
                Start-Sleep -Seconds 1
            }
        }
        Start-Process 'http://localhost:5173' | Out-Null
    }
    exit 0
} finally {
    Pop-Location
}
