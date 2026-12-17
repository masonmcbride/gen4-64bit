# Use the pinned uv environment for both cmd.exe and PowerShell.
$ErrorActionPreference = 'Stop'
$lockFile = "$PSScriptRoot/gen4/build/sources.lock.json"
$lock = Get-Content -Raw -LiteralPath $lockFile | ConvertFrom-Json
$tools = $lock.toolchains
if ($args.Count -and $args[0] -in 'platinum','heartgold') {
    $args = @('--game', $args[0]) + @($args | Select-Object -Skip 1)
}
if (!(Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue)) {
    throw 'Git for Windows is required on PATH.'
}
if (!(Test-Path -LiteralPath "$PSScriptRoot/.git")) { throw 'Run this command in your Git checkout.' }
# Ignore environment overrides for installers, Python distributions and indexes.
Get-ChildItem Env:UV_* | ForEach-Object { [Environment]::SetEnvironmentVariable($_.Name, $null) }
$uvDir = Join-Path $env:LOCALAPPDATA "gen4/uv/$($tools.uv_version)"
$uv = Join-Path $uvDir 'uv.exe'
if (!(Test-Path -LiteralPath $uv -PathType Leaf)) {
    [void][IO.Directory]::CreateDirectory($uvDir)
    $installer = Join-Path $uvDir 'install.ps1'
    & "$env:SystemRoot/System32/curl.exe" -fsSL --proto '=https' "https://astral.sh/uv/$($tools.uv_version)/install.ps1" -o $installer
    if ($LASTEXITCODE) { throw 'Could not download the Astral uv installer.' }
    $env:UV_UNMANAGED_INSTALL = $uvDir
    & "$env:SystemRoot/System32/WindowsPowerShell/v1.0/powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File $installer
    if ($LASTEXITCODE -or !(Test-Path -LiteralPath $uv)) { throw 'Could not install uv.' }
}
$version = & $uv --version
if ($LASTEXITCODE -or ($version -split ' ')[1] -ne $tools.uv_version) { throw 'Unexpected uv version.' }
$env:UV_PYTHON_INSTALL_DIR = & $uv python dir --no-config
if ($LASTEXITCODE -or !$env:UV_PYTHON_INSTALL_DIR) { throw 'uv could not locate its managed Python directory.' }
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONHOME = $null
$env:PYTHONPATH = $null
$env:VIRTUAL_ENV = $null
$env:CONDA_PREFIX = $null
& $uv run --no-config --isolated --managed-python --no-project --python "cpython-$($tools.python_version)" --no-build `
    --with "cmake==$($tools.cmake_version)" --with "ninja==$($tools.ninja_version)" `
    --script "$PSScriptRoot/gen4/build/build.py" @args
exit $LASTEXITCODE
