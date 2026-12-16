@echo off
setlocal
set "GEN4_MUTE=1"
set "game=platinum"
if "%~1"=="" goto play
if /i "%~1"=="platinum" goto play
if /i not "%~1"=="heartgold" exit /b 2
set "game=heartgold"
:play
if exist "%~dp0games\%game%.exe" goto launch
call "%~dp0build.cmd" %game%
if errorlevel 1 exit /b 1
:launch
start "" "%~dp0games\%game%.exe"
