$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $ProjectRoot "storage\runtime\processes.json"
if (-not (Test-Path $PidFile)) { Write-Output "No Historical Document AI Lite process record was found."; exit 0 }
$Record = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
$VitePath = Join-Path $ProjectRoot "frontend\node_modules\vite\bin\vite.js"
foreach ($Entry in @(@{ id=[int]$Record.backend_pid; expected="uvicorn" },@{ id=[int]$Record.frontend_pid; expected=$VitePath })) {
    $ProcessInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $($Entry.id)" -ErrorAction SilentlyContinue
    if (-not $ProcessInfo) { continue }
    $Command = [string]$ProcessInfo.CommandLine
    $BelongsToProject = if ($Entry.expected -eq "uvicorn") {
        $Command.Contains("uvicorn") -and $Command.Contains($ProjectRoot)
    } else {
        $Command.Contains($Entry.expected)
    }
    if ($BelongsToProject) {
        # A Windows venv can launch a separate Python interpreter that owns the socket.
        if ($Entry.expected -eq "uvicorn") {
            $Children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($Entry.id)"
            foreach ($Child in $Children) {
                if ($Child.Name -eq "python.exe" -and $Child.CommandLine.Contains("uvicorn app.main:app") -and $Child.CommandLine.Contains($ProjectRoot)) {
                    Stop-Process -Id $Child.ProcessId -ErrorAction SilentlyContinue
                }
            }
        }
        Stop-Process -Id $Entry.id -ErrorAction SilentlyContinue
    }
}
Remove-Item -LiteralPath $PidFile -Force
Write-Output "Historical Document AI Lite backend and frontend stopped."
