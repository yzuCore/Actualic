# Runs GitHub's "Regression tests" checks on this computer before you push.
#
# The regression job on GitHub installs only config/requirements.txt and requirements-music.txt, so the
# console packages (textual, numpy) are missing there. This script hides them the same way, which catches
# tests that pass here only because those packages happen to be installed.
#
#   scripts\ci-local.ps1           every check
#   scripts\ci-local.ps1 -Quick    the tests only

param([switch]$Quick)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$python = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "py" }
# The type matters: without it PowerShell turns a single argument into text and passes it one letter at a time.
[string[]]$prefix = if ($python -eq "py") { "-3.14" } else { @() }
$failed = @()

function Invoke-Check([string]$name, [scriptblock]$check) {
    Write-Host ""
    Write-Host "== $name" -ForegroundColor Cyan
    & $check
    if ($LASTEXITCODE -ne 0) { $script:failed += $name; Write-Host "FAILED: $name" -ForegroundColor Red }
}

function Test-Package([string]$name) {
    & $python @prefix -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('$name') is None)"
    return $LASTEXITCODE -eq 0
}

$hidden = "import sys, unittest`nfor name in ('textual', 'numpy', 'rich_pixels'): sys.modules[name] = None`n" +
          "result = unittest.main(module=None, argv=['ci', 'discover', '-s', 'tests', '-t', '.'], exit=False).result`n" +
          "sys.exit(0 if result.wasSuccessful() else 1)"

Invoke-Check "Tests without the console packages (as on GitHub)" { & $python @prefix -B -c $hidden }

if (-not $Quick) {
    Invoke-Check "Every test, with coverage" {
        if (-not (Test-Package "coverage")) {
            Write-Host "coverage isn't installed. Run: $python $prefix -m pip install -r config/requirements-dev.txt"
            $global:LASTEXITCODE = 1
            return
        }
        New-Item -ItemType Directory -Force runtime/coverage | Out-Null
        & $python @prefix -B -m coverage run -m unittest discover -s tests -t .
        if ($LASTEXITCODE -ne 0) { return }
        & $python @prefix -m coverage report --format=total
    }
    Invoke-Check "Undefined names (ruff, as on GitHub)" {
        if (-not (Test-Package "ruff")) {
            Write-Host "ruff isn't installed. Run: $python $prefix -m pip install -r config/requirements-dev.txt"
            $global:LASTEXITCODE = 1
            return
        }
        & $python @prefix -m ruff check --select F821,F822,F823 bot.py community core dashboard database lastfm management moderation security tests utilities web ecosystem
    }
    Invoke-Check "Website build" { & $python @prefix -B web/site/tools/build_site.py }
    $apps = Join-Path ([IO.Path]::GetTempPath()) "actualic-apps-check"
    Invoke-Check "Offline ecosystem apps" { & $python @prefix -B -m ecosystem all --out $apps }
    if (Get-Command node -ErrorAction SilentlyContinue) {
        Invoke-Check "App and dashboard JavaScript" {
            node --check ecosystem/app.js
            if ($LASTEXITCODE -ne 0) { return }
            foreach ($file in Get-ChildItem dashboard -Recurse -Filter *.js) {
                node --check $file.FullName
                if ($LASTEXITCODE -ne 0) { return }
            }
        }
    } else {
        Write-Host "`nSkipped the JavaScript checks: Node.js isn't installed." -ForegroundColor Yellow
    }
}

Write-Host ""
if ($failed.Count) {
    Write-Host "Failed: $($failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "Everything GitHub checks passed here." -ForegroundColor Green
