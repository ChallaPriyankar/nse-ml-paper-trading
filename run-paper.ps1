$CsvDir = $env:NSE_PAPER_CSV_DIR
$ErrorActionPreference = 'Stop'
$Project = $PSScriptRoot
$Python = (Get-Command python -ErrorAction Stop).Source
$Log = Join-Path $Project 'data\runner.log'
New-Item -ItemType Directory -Path (Split-Path $Log) -Force | Out-Null
Add-Content -LiteralPath $Log -Value (Get-Date -Format o)
$Arguments = @((Join-Path $Project 'paper.py'))
if ($CsvDir) { $Arguments += @('--csv-dir', $CsvDir) }
$Result = & $Python @Arguments 2>&1
$ExitCode = $LASTEXITCODE
$Result | Out-File -LiteralPath $Log -Append -Encoding utf8
exit $ExitCode
