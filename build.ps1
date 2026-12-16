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
# Probe the native compiler before fetching anything. No Visual Studio installer.
$llvm = $env:GEN4_LLVM_ROOT
if (!$llvm) {
    $clang = Get-Command clang.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($clang) {
        $llvm = $clang.Directory.Parent.FullName
    } elseif (Test-Path -LiteralPath "$env:ProgramFiles\LLVM\bin\clang.exe" -PathType Leaf) {
        $llvm = "$env:ProgramFiles\LLVM"
    } else {
        throw 'LLVM 23 is missing. Set GEN4_LLVM_ROOT or put native clang.exe on PATH.'
    }
}
$llvm = (Resolve-Path -LiteralPath $llvm).Path
foreach ($name in 'clang','clang++','lld-link','llvm-ar','llvm-ranlib','llvm-rc','llvm-readelf','llvm-objcopy') {
    if (!(Test-Path -LiteralPath "$llvm/bin/$name.exe" -PathType Leaf)) { throw "Missing $llvm/bin/$name.exe" }
}
$target = & "$llvm/bin/clang.exe" -dumpmachine
if ($LASTEXITCODE -or $target -notmatch '^x86_64-pc-windows-msvc') {
    throw "Expected native Windows x64 LLVM. This Clang targets $target."
}
$probe = Join-Path $env:TEMP ("gen4-" + [guid]::NewGuid().ToString('N') + '.exe')
try {
    @'
#include <windows.h>
#include <vector>
static_assert(__clang_major__ == 23);
int main() { return std::vector<int>{int(GetCurrentProcessId())}.empty(); }
'@ | & "$llvm/bin/clang++.exe" -std=c++17 -fuse-ld=lld -x c++ - -o $probe
    if ($LASTEXITCODE) { throw 'LLVM 23 could not link against the local Windows SDK and MSVC libraries. No downloads started.' }
} finally {
    [IO.File]::Delete($probe)
}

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
$env:GEN4_LLVM_ROOT = $llvm
$env:PATH = "$llvm\bin;$env:PATH"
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
