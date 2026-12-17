param([switch]$SkipInstall)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonVenv = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$RuntimeDir = Join-Path $ProjectRoot "storage\runtime"
$LogDir = Join-Path $ProjectRoot "storage\logs"
$PidFile = Join-Path $RuntimeDir "processes.json"
New-Item -ItemType Directory -Force -Path $RuntimeDir,$LogDir | Out-Null

# Starting twice must never attach a second worker pool to the same queue.
if (Test-Path -LiteralPath $PidFile) {
    $Record = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
    if ($Record.project_root -eq $ProjectRoot -and $Record.frontend_port -and
        (Get-Process -Id $Record.backend_pid -ErrorAction SilentlyContinue) -and
        (Get-Process -Id $Record.frontend_pid -ErrorAction SilentlyContinue)) {
        $ExistingUrl = "http://127.0.0.1:$($Record.frontend_port)"
        try { $ExistingHealth = Invoke-RestMethod -Uri "$ExistingUrl/api/health" -TimeoutSec 4 }
        catch { throw "Services are already running but did not respond. Check storage\logs before restarting." }
        if ($ExistingHealth.status -eq "ok") {
            Write-Output "Dashboard: $ExistingUrl"
            exit 0
        }
    }
}

if (-not (Test-Path $PythonVenv)) {
    if ($SkipInstall) { throw "Python environment missing. Run py -3.12 -m venv .venv and install backend requirements first." }
    py -3.12 -m venv (Join-Path $ProjectRoot ".venv")
}
if (-not $SkipInstall -and (-not (Test-Path (Join-Path $ProjectRoot ".venv\Lib\site-packages\fastapi")) -or -not (Test-Path (Join-Path $ProjectRoot ".venv\Lib\site-packages\psutil")) -or -not (Test-Path (Join-Path $ProjectRoot "frontend\node_modules\vite\bin\vite.js")))) {
    & $PythonVenv -m pip install -r (Join-Path $ProjectRoot "backend\requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }
    if (-not (Test-Path (Join-Path $ProjectRoot "frontend\node_modules\vite\bin\vite.js"))) {
        Push-Location (Join-Path $ProjectRoot "frontend")
        try { npm.cmd ci; if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." } }
        finally { Pop-Location }
    }
}
if (-not (Test-Path (Join-Path $ProjectRoot "frontend\node_modules\vite\bin\vite.js"))) {
    throw "Frontend dependencies are missing. Run .\start.ps1 to install them, or npm.cmd ci in frontend."
}

$ApiPort = 8000
while ((Get-NetTCPConnection -State Listen -LocalPort $ApiPort -ErrorAction SilentlyContinue) -and $ApiPort -lt 8010) { $ApiPort++ }
if (Get-NetTCPConnection -State Listen -LocalPort $ApiPort -ErrorAction SilentlyContinue) { throw "No free local API port was found between 8000 and 8010." }
# Vite binds IPv4 loopback. An unrelated IPv6 loopback listener can coexist.
$Port5173 = Get-NetTCPConnection -State Listen -LocalPort 5173 -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -ne "::1" }
$WebPort = if ($Port5173) { 5174 } else { 5173 }
$ExistingWeb = Get-NetTCPConnection -State Listen -LocalPort $WebPort -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -ne "::1" }
if ($ExistingWeb) { throw "Ports 5173 and 5174 are already in use. Stop an existing frontend service before starting." }
$Node = (Get-Command node.exe -ErrorAction Stop).Source
$NodeMajor = [int](& $Node -p "process.versions.node.split('.')[0]")
if ($NodeMajor -lt 20) { throw "Node.js 20 or newer is required (found major version $NodeMajor)." }
$Vite = Join-Path $ProjectRoot "frontend\node_modules\vite\bin\vite.js"
$FrontendEnv = Join-Path $ProjectRoot "frontend\.env.local"
"VITE_API_PROXY_TARGET=http://127.0.0.1:$ApiPort" | Set-Content -LiteralPath $FrontendEnv -Encoding ASCII
$BackendDir = Join-Path $ProjectRoot "backend"
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$ApiOut = Join-Path $LogDir "backend-$Stamp.out.log"
$ApiErr = Join-Path $LogDir "backend-$Stamp.err.log"
$WebOut = Join-Path $LogDir "frontend-$Stamp.out.log"
$WebErr = Join-Path $LogDir "frontend-$Stamp.err.log"
$Api = Start-Process -FilePath $PythonVenv -ArgumentList @("-m","uvicorn","app.main:app","--app-dir","`"$BackendDir`"","--host","127.0.0.1","--port","$ApiPort") -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $ApiOut -RedirectStandardError $ApiErr
$Web = Start-Process -FilePath $Node -ArgumentList @("`"$Vite`"","--host","127.0.0.1","--port","$WebPort","--strictPort") -WorkingDirectory (Join-Path $ProjectRoot "frontend") -WindowStyle Hidden -PassThru -RedirectStandardOutput $WebOut -RedirectStandardError $WebErr
@{ backend_pid=$Api.Id; backend_port=$ApiPort; frontend_pid=$Web.Id; frontend_port=$WebPort; project_root=$ProjectRoot } | ConvertTo-Json | Set-Content -LiteralPath $PidFile -Encoding UTF8
$Healthy = $false
for ($Attempt = 0; $Attempt -lt 25; $Attempt++) {
    Start-Sleep -Seconds 1
    if ($Api.HasExited -or $Web.HasExited) { break }
    try {
        $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$WebPort/api/health" -TimeoutSec 2
        if ($Health.status -eq "ok") { $Healthy=$true; break }
    } catch { continue }
}
if (-not $Healthy) {
    & (Join-Path $ProjectRoot "stop.ps1")
    throw "A service exited during startup. Review storage\logs for details."
}
Write-Output "Dashboard: http://127.0.0.1:$WebPort"
Write-Output "API health: http://127.0.0.1:$ApiPort/api/health"
Write-Output "Stop both services: .\stop.ps1"
