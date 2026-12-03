$uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $uv) {
    [Console]::Error.WriteLine('Install uv and reopen PowerShell. See https://docs.astral.sh/uv/getting-started/installation/.')
    exit 1
}

$pythonVersion = (Get-Content -LiteralPath (Join-Path $PSScriptRoot '../backend/.python-version') -Raw).Trim()
& $uv.Source run --no-project --python $pythonVersion python -u (Join-Path $PSScriptRoot 'local_forge.py') @args
exit $LASTEXITCODE
