$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

Push-Location -LiteralPath $root
try {
    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        uv venv --python 3.12 .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
    }
    uv pip install --python .venv/Scripts/python.exe -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the Python dependencies.' }

    Push-Location -LiteralPath 'desktop/reader-src'
    try {
        pnpm install --frozen-lockfile
        if ($LASTEXITCODE -ne 0) { throw 'Could not install the reader dependencies.' }
        pnpm run build
        if ($LASTEXITCODE -ne 0) { throw 'Could not build the reader.' }
    } finally {
        Pop-Location
    }

    $localDir = Join-Path $root '.local'
    [void][System.IO.Directory]::CreateDirectory($localDir)
    $demoTemp = Join-Path $localDir ('demo-' + [guid]::NewGuid().ToString('N'))
    & .\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider --basetemp $demoTemp `
        'desktop/tests/test-desktop-service.py::test_production_note_followup_and_saved_edit_use_desktop_key'
    if ($LASTEXITCODE -ne 0) { throw 'The demo workflow did not pass.' }
} finally {
    Pop-Location
}
