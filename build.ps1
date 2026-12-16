# Windows PowerShell 5.1 and PowerShell 7. All managed tools stay in the checkout.
$ErrorActionPreference = 'Stop'
$tools = Join-Path $PSScriptRoot 'build\toolchains\windows'
$managed = !$env:GEN4_MSYS2_ROOT
$root = if ($managed) { Join-Path $tools 'msys64' } else { $env:GEN4_MSYS2_ROOT }
$bash = Join-Path $root 'usr\bin\bash.exe'
$clang = Join-Path $root 'clang64'
$python = Join-Path $clang 'bin\python.exe'
$lock = Join-Path $PSScriptRoot 'gen4\build\sources.lock.json'
$pin = (Get-Content -Raw -LiteralPath $lock | ConvertFrom-Json).toolchains.windows
$packages = @($pin.msys) + @($pin.clang64 | ForEach-Object { "mingw-w64-clang-x86_64-$_" })
$stamp = Join-Path $tools 'installed.txt'
$signature = "$root $($pin.sha256) $($packages -join ' ')"
$refresh = $args -contains '--bootstrap'
$buildArgs = @($args | Where-Object { $_ -ne '--bootstrap' })

function Install-Gen4Tools {
    Write-Host 'First build. Downloading the Windows build tools into build\toolchains ...'
    $archive = Join-Path $tools ([IO.Path]::GetFileName($pin.url))
    if (!(Test-Path -LiteralPath $archive) -or
        (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ne $pin.sha256) {
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing -Uri $pin.url -OutFile "$archive.download"
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath "$archive.download").Hash -ne $pin.sha256) {
            throw 'Windows tool download failed checksum verification. Retry the build.'
        }
        Move-Item -Force -LiteralPath "$archive.download" -Destination $archive
    }
    $stage = Join-Path $tools "unpack-$PID"
    & $archive -y "-o$stage"
    if ($LASTEXITCODE) { throw "Windows tool extraction failed ($LASTEXITCODE)." }
    Move-Item -LiteralPath (Join-Path $stage 'msys64') -Destination $root
    [IO.Directory]::Delete($stage)
}

function Invoke-Gen4Setup([string]$command) {
    & $bash -lc $command
    if ($LASTEXITCODE) { throw "Tool setup failed ($LASTEXITCODE). Rerun .\build.cmd to retry." }
}

function Test-Gen4Tools {
    foreach ($name in 'bash', 'gcc', 'g++', 'python3', 'ninja', 'pkgconf', 'patch') {
        if (!(Test-Path -LiteralPath (Join-Path $root "usr\bin\$name.exe"))) { return $false }
    }
    foreach ($name in 'python', 'git', 'clang', 'clang++', 'llvm-objcopy', 'llvm-windres', 'cmake', 'ninja', 'glslangValidator', 'spirv-val') {
        if (!(Test-Path -LiteralPath (Join-Path $clang "bin\$name.exe"))) { return $false }
    }
    return $true
}

if ($managed) {
    [IO.Directory]::CreateDirectory($tools) | Out-Null
    if (!(Test-Path -LiteralPath $root)) { Install-Gen4Tools }
    if ($refresh -or !(Test-Gen4Tools) -or !(Test-Path -LiteralPath $stamp) -or
        [IO.File]::ReadAllText($stamp) -ne $signature) {
        Write-Host 'Preparing compilers and resource tools. The first build can take several minutes.'
        Invoke-Gen4Setup 'true'
        # MSYS2 updates its core first. Resume in a new shell for the other packages.
        Invoke-Gen4Setup 'pacman -Syuu --noconfirm'
        Invoke-Gen4Setup 'pacman -Syuu --noconfirm'
        Invoke-Gen4Setup "pacman -S --needed --noconfirm $($packages -join ' ')"
        if (!(Test-Gen4Tools)) { throw 'Windows tool setup is incomplete. Rerun .\build.cmd.' }
        [IO.File]::WriteAllText($stamp, $signature)
    }
} elseif ($refresh) {
    Invoke-Gen4Setup "pacman -S --needed --noconfirm $($packages -join ' ')"
} elseif (!(Test-Gen4Tools)) {
    throw 'GEN4_MSYS2_ROOT points to an incomplete installation. Unset it to use local tools or run .\build.cmd --bootstrap.'
}

$variables = @{
    GEN4_MSYS2_ROOT = $root
    GEN4_LLVM_ROOT = $clang
    GEN4_WINDOWS_TOOLCHAIN = $clang
    GEN4_VULKAN_INCLUDE = Join-Path $clang 'include'
    PYTHONDONTWRITEBYTECODE = '1'
    PYTHONUTF8 = '1'
    PATH = "$(Join-Path $clang 'bin');$env:PATH"
}
$previous = @{}
try {
    foreach ($key in $variables.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key)
        [Environment]::SetEnvironmentVariable($key, $variables[$key])
    }
    & $python (Join-Path $PSScriptRoot 'gen4\build\build.py') @buildArgs
    if ($LASTEXITCODE) { throw "Build failed ($LASTEXITCODE)." }
} finally {
    foreach ($key in $previous.Keys) { [Environment]::SetEnvironmentVariable($key, $previous[$key]) }
}
