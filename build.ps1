# Use the pinned uv environment for both cmd.exe and PowerShell.
$ErrorActionPreference = 'Stop'
# Direct PowerShell invocations must also run in the batch file's local
# environment. Never change the caller's temp, cache or Python settings.
if ($env:PSModuleAnalysisCachePath -ne "$PSScriptRoot\build\cache\local\ModuleAnalysisCache") {
    & "$PSScriptRoot\build.cmd" @args
    exit $LASTEXITCODE
}
Set-Location -LiteralPath $PSScriptRoot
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

$downloads = "$PSScriptRoot\build\downloads"
[void][IO.Directory]::CreateDirectory($downloads)
$work = Join-Path $env:TEMP ([guid]::NewGuid().ToString('N').Substring(0, 12))
[void][IO.Directory]::CreateDirectory($work)

function Get-BuildDownload($pin) {
    $file = Join-Path $downloads ([IO.Path]::GetFileName($pin.url))
    if ((Test-Path -LiteralPath $file -PathType Leaf) -and
        (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash -eq $pin.sha256) {
        return $file
    }
    $part = Join-Path $work 'download'
    & "$env:SystemRoot/System32/curl.exe" --disable -fsSL --proto '=https' --retry 2 --max-filesize $pin.size $pin.url -o $part
    if ($LASTEXITCODE -or (Get-FileHash -Algorithm SHA256 -LiteralPath $part).Hash -ne $pin.sha256) {
        throw "Download verification failed for $($pin.url)"
    }
    Move-Item -Force -LiteralPath $part -Destination $file
    return $file
}

$env:UV_CACHE_DIR = "$work\uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$PSScriptRoot\build\tools\python"
$env:UV_PYTHON_BIN_DIR = "$PSScriptRoot\build\tools\bin"
$env:UV_PYTHON_INSTALL_BIN = '0'
$env:UV_PYTHON_NO_REGISTRY = '1'
$env:UV_TOOL_DIR = "$PSScriptRoot\build\tools\uv"
$env:UV_TOOL_BIN_DIR = $env:UV_PYTHON_BIN_DIR
$env:XDG_CACHE_HOME = "$PSScriptRoot\build\cache"
$env:CLANG_MODULE_CACHE_PATH = "$work\clang"
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONHOME = $null
$env:PYTHONPATH = $null
$env:VIRTUAL_ENV = $null
$env:CONDA_PREFIX = $null
$env:GEN4_DOWNLOADS = $downloads
$env:GEN4_BUILD_WORK = $work
try {
    # CMake and Ninja record absolute tool and Python paths. Keep one small
    # environment at a stable path; only download/extract wheels when pins change.
    $environment = "$PSScriptRoot\build\tools\environment"
    $python = Join-Path $environment 'Scripts\python.exe'
    $receipt = Join-Path $environment '.gen4-tools'
    $key = $tools.python_version + ':' + ($tools.windows_wheels.sha256 -join ':')
    $ready = (Test-Path -LiteralPath $python -PathType Leaf) -and
        (Test-Path -LiteralPath $receipt -PathType Leaf) -and
        [IO.File]::ReadAllText($receipt) -eq $key
    if ($ready) {
        $check = @'
import sys, platform, importlib.metadata as m
from pathlib import Path
import cmake
assert platform.python_version() == sys.argv[1]
assert m.version('cmake') == sys.argv[2] and m.version('ninja') == sys.argv[3]
assert Path(cmake.CMAKE_BIN_DIR, 'cmake.exe').is_file()
assert Path(sys.executable).with_name('ninja.exe').is_file()
'@
        & $python -I -B -c $check $tools.python_version $tools.cmake_version $tools.ninja_version
        $ready = $LASTEXITCODE -eq 0
    }
    if (!$ready) {
        $archive = Get-BuildDownload $tools.windows_uv
        $uv = Join-Path $work 'uv.exe'
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($archive)
        try {
            [IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry('uv.exe'), $uv)
        } finally { $zip.Dispose() }
        $version = & $uv --version
        if ($LASTEXITCODE -or ($version -split ' ')[1] -ne $tools.uv_version) { throw 'Unexpected uv version.' }
        & $uv --no-config venv --clear --managed-python --python "cpython-$($tools.python_version)" $environment
        if ($LASTEXITCODE) { throw 'Could not prepare the managed build environment.' }
        $packages = @()
        foreach ($wheel in $tools.windows_wheels) {
            $packages += Get-BuildDownload $wheel
        }
        & $uv --no-config pip install --python $python --no-build --no-index --no-deps @packages
        if ($LASTEXITCODE) { throw 'Could not install the pinned build tools.' }
        [IO.File]::WriteAllText($receipt, $key)
    }
    & $python -X utf8 -E -s -B "$PSScriptRoot/gen4/build/build.py" @args
    $result = $LASTEXITCODE
    if ($result -eq 0) {
        # Transparent NTFS compression keeps the portable tools usable in place.
        # Other filesystems can decline it without failing a successful build.
        try {
            & "$env:SystemRoot/System32/compact.exe" /C /I /Q "/S:$PSScriptRoot\build\tools" 2>$null | Out-Null
        } catch { }
    }
} finally {
    # Only the environment we created on this invocation. Cached downloads
    # and the stable build environment survive for the next pull and rebuild.
    [IO.Directory]::Delete($work, $true)
}
exit $result
