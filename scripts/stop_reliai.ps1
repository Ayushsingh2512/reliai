[CmdletBinding()]
param(
    [switch]$RemoveVolumes
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Push-Location $RepoRoot

try {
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
        exit 1
    }

    $argsList = @('compose', '--profile', 'jobs', 'down')
    if ($RemoveVolumes) {
        $argsList += '-v'
    }

    $ctx = if ($env:RELIAI_DOCKER_CONTEXT) { $env:RELIAI_DOCKER_CONTEXT.Trim() } else { '' }
    Write-Host '[INFO] Stopping all ReliAI containers...' -ForegroundColor Cyan
    if ($ctx) {
        & docker --context $ctx @argsList
    } else {
        & docker @argsList
    }
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
