# ReliAI study handoff

The formal detection and RCA study is paused by request. Wait for explicit
authorization before running any condition on either laptop. This includes
single-condition runs, retries, and automated or manual resumes.

## Saved progress

| Artifact | Contents |
| --- | --- |
| [Formal S1 raw attempt](../../experiments/results/2026-12-04-formal-s1-first-pair.jsonl) | Pinned images and settings, one failed hybrid attempt, and the Compose cleanup error. The threshold condition was interrupted before it wrote a result. |
| [Formal S1 summary](../../experiments/results/2026-12-04-formal-s1-first-pair-summary.csv) | Zero completed observation windows, zero measured misses, and one failed attempt. |
| [S1 RCA status records](../../experiments/results/2026-12-04-formal-s1-rca-blocked.jsonl) | All five conditions were blocked by the unavailable threshold evidence package. |
| [Historical paired S1 pilot](../../experiments/results/2026-12-04-s1-paired-pilot.jsonl) | Two completed operational smoke trials. The formal matrix has a separate detector profile and sample count. |

The original verification stack is `reliai-verify-20261203234439`. The failed
formal attempt used `reliai-verify-eval-s1-1-0e0974a89f`. Its Docker logs remain
with its stopped containers. The stop command finished successfully and no
containers in that project remained running. The original laptop retains
the `reliai-verify-eval-s1-1-0e0974a89f_postgres_data` and
`reliai-verify-eval-s1-1-0e0974a89f_redis_data` volumes.
The next formal trial needs a fresh Compose project and a fresh result file.
The failed attempt predates source changes that affect the manifest fingerprint.

To inspect the retained trial logs on the original laptop, run this read-only
command from the workspace root.

```powershell
docker --context desktop-linux compose --env-file .env.example -f docker-compose.yml -f docker-compose.verify.yml -p reliai-verify-eval-s1-1-0e0974a89f logs --no-color
```

## Copy the workspace

Use an empty destination on a transfer drive. Run this in PowerShell from
`D:\ReliAI`. The file list copies current working files, including uncommitted
study code and results. Review the destination before transferring it.

```powershell
Set-Location -LiteralPath 'D:\ReliAI'
$reliaiTransfer = 'E:\ReliAI-study-transfer'
if (Test-Path -LiteralPath $reliaiTransfer) { throw 'Choose a new transfer directory' }
$reliaiSource = (Get-Location).Path
New-Item -ItemType Directory -Path $reliaiTransfer -ErrorAction Stop | Out-Null
$reliaiFiles = git -c core.quotepath=false ls-files --cached --others --exclude-standard -- .
if ($LASTEXITCODE -ne 0) { throw 'Could not inventory the workspace' }
$reliaiFiles | Sort-Object -Unique | Where-Object {
    $_ -notmatch '^(Job_Application_Portal\.zip$|job-application-practical/|\.aws/)'
} | ForEach-Object {
    $reliaiName = Split-Path -Leaf $_
    if ($reliaiName -eq '.env.example' -or $reliaiName -notmatch '^\.env($|\.)') {
        $reliaiInput = Join-Path $reliaiSource $_
        if (Test-Path -LiteralPath $reliaiInput -PathType Leaf) {
            $reliaiOutput = Join-Path $reliaiTransfer $_
            [IO.Directory]::CreateDirectory((Split-Path -Parent $reliaiOutput)) | Out-Null
            Copy-Item -LiteralPath $reliaiInput -Destination $reliaiOutput -ErrorAction Stop
        }
    }
}
```

Copy the resulting directory onto the destination laptop. Keep the original
study results, Docker containers, databases, and named volumes on the first
laptop. If you transfer the optional order-service wheelhouse, include its
`SHA256SUMS` file and follow the [wheelhouse build procedure](../../README.md#recovering-an-order-service-build-after-a-pypi-failure).

## Destination checks while paused

The following checks only inspect the Docker engine, Python, Compose
configuration, and copied records. They do not start a stack or an evaluation.
Update the path to the copied directory if necessary.

```powershell
Set-Location -LiteralPath 'D:\ReliAI-study'
docker --context desktop-linux info --format '{{.ServerVersion}}'
python --version
docker --context desktop-linux compose --env-file .env.example -f docker-compose.yml -f docker-compose.verify.yml --profile jobs --profile test config --quiet
Get-ChildItem -LiteralPath 'experiments/results' -Filter '2026-12-04-formal*'
```

## Commands for after explicit authorization

- Confirm the copied raw attempt and summary are present. Record the new
  laptop's Docker version and resource allocation. Keep enough disk space for
  separate trial volumes and image layers.
- Use a new image project and output filename. The formal runner starts each
  detection condition in a new Compose project and retains its volumes.
  Reuse the new project's exact image IDs, source, seed, and settings for a
  resume. The default serial workload spends at least 15 hours and 46 minutes
  in baseline and observation windows.
- Confirm the provider condition before running RCA. Use `none` for the
  deterministic baseline, `mock` for labelled integration, and `live` only
  with an existing valid Gemini key and supported model. Keep any real key
  in the destination's local environment and out of the transfer bundle.
- Generate packets only from completed baselines or live-provider results.
  Keep the answer key with the coordinator. Collect two independent
  submissions before calculating agreement.

The commands below start formal work. Save them for the explicit go-ahead.

```powershell
Set-Location -LiteralPath 'D:\ReliAI-study'
$reliaiPython = Join-Path (Get-Location) '.study-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $reliaiPython)) { python -m venv .study-venv }
& $reliaiPython -m pip install -e './backend'
if ($LASTEXITCODE -ne 0) { throw 'Study Python dependencies could not be installed' }
$reliaiImageProject = 'reliai-study-images-' + (Get-Date -Format 'yyyyMMddHHmmss')
$reliaiCompose = @('--env-file','.env.example','-f','docker-compose.yml','-f','docker-compose.verify.yml','-p',$reliaiImageProject)
docker --context desktop-linux compose @reliaiCompose build backend api-gateway user-service order-service
if ($LASTEXITCODE -ne 0) { throw 'Study image build failed' }
& $reliaiPython experiments/runner.py --formal --image-project $reliaiImageProject --seed 20261204 --output experiments/results/formal-detection-destination.jsonl --resume
& $reliaiPython experiments/analysis/results_analysis.py experiments/results/formal-detection-destination.jsonl --csv experiments/results/formal-detection-destination.csv
```

Save the value of `$reliaiImageProject` from the first run. To resume after
an interruption, set it to that saved value and rerun the detection command
without rebuilding the images. A new source fingerprint or image ID requires
a new output file. Leave the previous raw results in place.

```powershell
$env:PYTHONPATH = 'backend'
& $reliaiPython -m experiments.analysis.rca_trials experiments/results/formal-detection-destination.jsonl --provider none --output experiments/results/formal-rca-destination-offline.jsonl --resume
```

Substitute `--provider mock` or `--provider live` and select a separate
output file once that condition is authorized. Follow the
[grading rubric](grading-rubric.md) for packets, independent grading, and agreement.
