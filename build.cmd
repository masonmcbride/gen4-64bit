@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "TEMP=%~dp0build\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "LOCALAPPDATA=%~dp0build\cache\local"
set "APPDATA=%~dp0build\cache\roaming"
set "PSModuleAnalysisCachePath=%LOCALAPPDATA%\ModuleAnalysisCache"
for %%D in ("%TEMP%" "%LOCALAPPDATA%" "%APPDATA%") do (
    if not exist "%%~D\" (
        mkdir "%%~D" || exit /b 1
    )
)
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0build.ps1" %*
exit /b %errorlevel%
