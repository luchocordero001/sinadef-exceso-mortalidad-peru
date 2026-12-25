param(
    [switch]$CheckOnly,
    [switch]$Force
)

# Copia este archivo como run_daily_sinadef.ps1 (ignorado en git) y completa tus valores locales.
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$env:GOOGLE_APPLICATION_CREDENTIALS = "C:\ruta\a\tu-service-account.json"
$env:GCP_PROJECT_ID = "TU_PROYECTO_GCP"

$py = ".\.venv\Scripts\python.exe"
$script = ".\src\daily_sinadef_job.py"

$argsList = @($script, "--project", $env:GCP_PROJECT_ID, "--dataset", "sinadef_vigilancia", "--location", "US")
if ($CheckOnly) { $argsList += "--check-only" }
if ($Force) { $argsList += "--force" }

& $py @argsList
exit $LASTEXITCODE
