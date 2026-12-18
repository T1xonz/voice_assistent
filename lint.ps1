$ErrorActionPreference = 'Stop'
$originalPath = $env:Path
Push-Location -LiteralPath $PSScriptRoot
try {
    & .\.venv\Scripts\python.exe -m ruff check app tests
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    # ESLint 10 and Vite need a newer runtime than Node 22.11.
    $version = [version](node -p "process.versions.node")
    if (-not (($version.Major -eq 20 -and $version.Minor -ge 19) -or
              ($version.Major -eq 22 -and $version.Minor -ge 13) -or
              $version.Major -ge 24)) {
        Write-Host "Node $version is unsupported. Using Node 24 via npm for this run."
        $node24 = npm.cmd exec --yes --package=node@24 -- node -p "process.execPath"
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $env:Path = (Split-Path -Parent $node24) + ';' + $originalPath
    }

    npm.cmd --prefix frontend run lint
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm.cmd --prefix frontend run typecheck
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    $env:Path = $originalPath
    Pop-Location
}
