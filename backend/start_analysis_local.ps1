param(
    [Parameter(Mandatory = $true)]
    [string]$PythonExe,

    [ValidateRange(1024, 65535)]
    [int]$Port = 8001
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "Python executable not found: $PythonExe"
}

$PythonExe = (Resolve-Path -LiteralPath $PythonExe).Path
$environmentKeys = @(
    "AOCE_DB_PATH",
    "JWT_SECRET_KEY",
    "ANALYSIS_AGENT_ENABLED",
    "DATA_MODE",
    "CIRIUM_ENABLED",
    "CIRIUM_REQUEST_BUDGET",
    "CIRIUM_INITIAL_USED",
    "CIRIUM_CLIENT_ID",
    "CIRIUM_CLIENT_SECRET",
    "FLIGHT_INTEGRATION_ENABLED",
    "FLIGHT_API_KEY",
    "FLIGHT_CLIENT_ID",
    "FLIGHT_CLIENT_SECRET",
    "GOOGLE_API_KEY",
    "LLM_PROVIDER",
    "OLLAMA_BASE_URL",
    "AOCE_MOCK_OPEN_METEO",
    "WEATHERAPI_KEY",
    "OPENSKY_STATES_CREDIT_BUDGET",
    "OPENSKY_FLIGHTS_CREDIT_BUDGET",
    "OPENSKY_TRACKS_CREDIT_BUDGET",
    "OPENSKY_AUTH_BUDGET",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "NO_PROXY",
    "no_proxy"
)
$previousEnvironment = @{}
foreach ($key in $environmentKeys) {
    $previousEnvironment[$key] = [Environment]::GetEnvironmentVariable(
        $key,
        "Process"
    )
}

$localDatabase = Join-Path $env:TEMP (
    "aoce-analysis-local-" + [guid]::NewGuid().ToString("N") + ".sqlite"
)

try {
    [Environment]::SetEnvironmentVariable("AOCE_DB_PATH", $localDatabase, "Process")
    [Environment]::SetEnvironmentVariable("JWT_SECRET_KEY", [guid]::NewGuid().ToString("N"), "Process")
    [Environment]::SetEnvironmentVariable("ANALYSIS_AGENT_ENABLED", "true", "Process")
    [Environment]::SetEnvironmentVariable("DATA_MODE", "synthetic", "Process")
    [Environment]::SetEnvironmentVariable("CIRIUM_ENABLED", "false", "Process")
    [Environment]::SetEnvironmentVariable("CIRIUM_REQUEST_BUDGET", "0", "Process")
    [Environment]::SetEnvironmentVariable("CIRIUM_INITIAL_USED", "0", "Process")
    [Environment]::SetEnvironmentVariable("CIRIUM_CLIENT_ID", "", "Process")
    [Environment]::SetEnvironmentVariable("CIRIUM_CLIENT_SECRET", "", "Process")
    [Environment]::SetEnvironmentVariable("FLIGHT_INTEGRATION_ENABLED", "false", "Process")
    [Environment]::SetEnvironmentVariable("FLIGHT_API_KEY", "", "Process")
    [Environment]::SetEnvironmentVariable("FLIGHT_CLIENT_ID", "", "Process")
    [Environment]::SetEnvironmentVariable("FLIGHT_CLIENT_SECRET", "", "Process")
    [Environment]::SetEnvironmentVariable("GOOGLE_API_KEY", "", "Process")
    [Environment]::SetEnvironmentVariable("LLM_PROVIDER", "ollama", "Process")
    [Environment]::SetEnvironmentVariable("OLLAMA_BASE_URL", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("AOCE_MOCK_OPEN_METEO", "true", "Process")
    [Environment]::SetEnvironmentVariable("WEATHERAPI_KEY", "", "Process")
    [Environment]::SetEnvironmentVariable("OPENSKY_STATES_CREDIT_BUDGET", "0", "Process")
    [Environment]::SetEnvironmentVariable("OPENSKY_FLIGHTS_CREDIT_BUDGET", "0", "Process")
    [Environment]::SetEnvironmentVariable("OPENSKY_TRACKS_CREDIT_BUDGET", "0", "Process")
    [Environment]::SetEnvironmentVariable("OPENSKY_AUTH_BUDGET", "0", "Process")
    [Environment]::SetEnvironmentVariable("HTTP_PROXY", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("HTTPS_PROXY", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("ALL_PROXY", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("http_proxy", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("https_proxy", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("all_proxy", "http://127.0.0.1:9", "Process")
    [Environment]::SetEnvironmentVariable("NO_PROXY", "localhost,127.0.0.1", "Process")
    [Environment]::SetEnvironmentVariable("no_proxy", "localhost,127.0.0.1", "Process")

    Push-Location $PSScriptRoot
    try {
        $runtimeCheck = @"
from app.delay_model.predictor import _load
_load()
import app.main
"@
        & $PythonExe -c $runtimeCheck
        if ($LASTEXITCODE -ne 0) {
            throw "The selected Python runtime failed the model-integrity or AOCE import check."
        }

        Write-Output "Disposable SQLite database: $localDatabase"
        Write-Output "Cirium synthetic mode and the local Open-Meteo fixture are active; external provider calls are blocked."
        Write-Output "Frontend command: `$env:VITE_API_BASE_URL='http://127.0.0.1:$Port'; npm run dev -- --host 127.0.0.1 --port 5174"
        & $PythonExe -m uvicorn app.main:app --host 127.0.0.1 --port $Port
        if ($LASTEXITCODE -ne 0) {
            throw "AOCE backend exited with code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    foreach ($key in $environmentKeys) {
        [Environment]::SetEnvironmentVariable(
            $key,
            $previousEnvironment[$key],
            "Process"
        )
    }
}
