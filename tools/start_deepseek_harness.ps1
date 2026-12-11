param(
    [switch]$NoOpen,
    [switch]$Check
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$package = '@deepseek-ai/dsh@0.1.5-rc.3'
$npmRunner = (Get-Command npx.cmd -ErrorAction Stop).Source

Push-Location -LiteralPath $projectRoot
try {
    if ($Check) {
        & $npmRunner --yes $package --version
        $runExitCode = $LASTEXITCODE
    } else {
        $listener = Get-NetTCPConnection -LocalPort 3080 -State Listen -ErrorAction SilentlyContinue
        if ($listener) {
            throw 'Port 3080 is already in use. Check the existing service before starting another Harness.'
        }
        Write-Host "Workspace: $projectRoot"
        Write-Host 'Select this workspace and deepseek-flash in the Harness UI.'
        Write-Host 'Read docs/workflow/README.md for task 001.'
        $runArgs = @('--yes', $package, 'web', '--host', '127.0.0.1', '--port', '3080')
        if ($NoOpen) { $runArgs += '--no-open' }
        & $npmRunner @runArgs
        $runExitCode = $LASTEXITCODE
    }
} finally {
    Pop-Location
}
exit $runExitCode
