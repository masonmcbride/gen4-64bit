# Run on Windows x64. Leave the playable checkout in a new folder.
param(
    [string]$Source = 'https://github.com/masonmcbride/gen4-64bit.git',
    [string]$Branch = 'main',
    [string]$Destination = (Join-Path "$PSScriptRoot/../../build" ('pt-' + [guid]::NewGuid().ToString('N').Substring(0, 6)))
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne 'Win32NT' -or ![Environment]::Is64BitOperatingSystem) {
    throw 'Run on Windows x64 with a Vulkan driver.'
}
if (Test-Path -LiteralPath $Destination) { throw 'Choose a new destination for the clean build.' }
$Destination = [IO.Path]::GetFullPath($Destination)
$root = [IO.Path]::GetFullPath("$PSScriptRoot/../../")
if (!$Destination.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The benchmark destination must be inside this checkout.'
}
$eventName = 'Local\Gen4Frame-' + [guid]::NewGuid().ToString('N')
$frame = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::ManualReset, $eventName)
$previous = @{}
try {
    $scratch = [IO.Directory]::CreateDirectory((Join-Path $root 'build/tmp'))
    foreach ($key in 'TEMP','TMP','TMPDIR') {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key)
        [Environment]::SetEnvironmentVariable($key, $scratch.FullName)
    }
    # Use the freshly generated cartridge and an isolated profile.
    foreach ($key in 'GEN4_MUTE','GEN4_FIRST_FRAME_EVENT','GEN4_RUNTIME_DIR','PLATINUM_CARTRIDGE','PLATINUM_SAVE','PLATINUM_FIRMWARE') {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key)
        [Environment]::SetEnvironmentVariable($key, $null)
    }
    $env:GEN4_MUTE = '1'
    $clock = [Diagnostics.Stopwatch]::StartNew()
    & git.exe clone --quiet --branch $Branch -- $Source $Destination
    if ($LASTEXITCODE) { throw 'Source checkout failed.' }
    $checkout = $clock.Elapsed.TotalSeconds
    $revision = & git.exe -C $Destination rev-parse HEAD
    if ($LASTEXITCODE) { throw 'Cannot read checkout revision.' }
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath "$Destination\gen4\build\sources.lock.json").Hash
    & "$Destination\build.cmd" platinum
    if ($LASTEXITCODE) { throw 'Source build failed.' }
    $built = $clock.Elapsed.TotalSeconds
    $env:GEN4_FIRST_FRAME_EVENT = $eventName
    $game = Start-Process -FilePath "$Destination\games\Platinum.exe" -PassThru
    while (!$frame.WaitOne(50)) {
        if ($game.HasExited) { throw 'The launcher exited before presenting a frame.' }
        if (($clock.Elapsed.TotalSeconds - $built) -gt 60) { throw 'Timed out waiting for the first frame.' }
    }
    $clock.Stop()
    $total = $clock.Elapsed.TotalSeconds
    $report = [ordered]@{
        commit = $revision
        windows = [Environment]::OSVersion.VersionString
        processors = [Environment]::ProcessorCount
        sourceLockSHA256 = $hash
        remote = $Source -match '^https://'
        checkoutSeconds = $checkout
        buildSeconds = $built - $checkout
        launchSeconds = $total - $built
        totalSeconds = $total
        underOneMinute = $total -lt 60
        muted = $true
        checkout = $Destination
    } | ConvertTo-Json
    $report | Set-Content -LiteralPath "$Destination\build\first-frame.json" -Encoding UTF8
    Write-Output $report
    if ($total -ge 60) { throw 'Exceeded the 60-second target.' }
} finally {
    $frame.Dispose()
    foreach ($key in $previous.Keys) { [Environment]::SetEnvironmentVariable($key, $previous[$key]) }
}
