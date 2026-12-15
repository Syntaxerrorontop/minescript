@echo off
setlocal EnableExtensions DisableDelayedExpansion

for %%I in ("%~dp0.") do set "MSJR_ROOT=%%~fI"
set "MSJR_INSTALLER=%MSJR_ROOT%\installer\msjr_installer.py"

if exist "%MSJR_INSTALLER%" goto :installer_exists
echo [FAIL] Could not find msjr_installer.py at "%MSJR_INSTALLER%".
exit /b 1

:installer_exists
set "CLI_PYTHON="
set "CLI_INSTANCE="
set "CLI_NONINTERACTIVE=0"
set "_EMPTY_COUNT=0"
call :parse_args %*

call :discover_python
if defined MSJR_PY goto :launch_installer

if not "%CLI_NONINTERACTIVE%"=="1" goto :bootstrap_menu
echo [FAIL] No compatible Python 3.11+ (64-bit) interpreter was detected.
echo        Pass --python "C:\Path\to\python.exe" or run install.bat interactively.
exit /b 1

:bootstrap_menu
echo.
echo MSJR - MineScript Java Runtime
echo Made by Syntax Studios - Designing the future.
echo Website: https://syntax-studios.org
echo ========================================================
echo [WARN] No compatible Python 3.11+ (64-bit) interpreter was detected automatically.
echo        Recommended version: Python 3.15 x64
echo.
echo   [1] Enter custom Python executable path
echo   [2] Install recommended Python 3.15 (winget)
echo   [3] Refresh detection
echo   [0] Exit
echo.
set "BOOTSTRAP_CHOICE="
set /p "BOOTSTRAP_CHOICE=Select option: "
if not defined BOOTSTRAP_CHOICE goto :empty_choice
set "_EMPTY_COUNT=0"
set "BOOTSTRAP_CHOICE=%BOOTSTRAP_CHOICE: =%"

if "%BOOTSTRAP_CHOICE%"=="0" goto :user_exit
if "%BOOTSTRAP_CHOICE%"=="1" goto :manual_python
if "%BOOTSTRAP_CHOICE%"=="2" goto :install_winget
if "%BOOTSTRAP_CHOICE%"=="3" goto :refresh_discovery

echo [WARN] Choose 1, 2, 3, or 0.
goto :bootstrap_menu

:empty_choice
set /a "_EMPTY_COUNT+=1"
if %_EMPTY_COUNT% GEQ 5 (
    echo [WARN] End of input reached; exiting MSJR installer.
    exit /b 1
)
echo [WARN] Choose 1, 2, 3, or 0.
goto :bootstrap_menu

:user_exit
echo Exiting MSJR installer.
exit /b 0

:manual_python
set "CUSTOM_PY_RAW="
set /p "CUSTOM_PY_RAW=Enter path to python.exe (blank to go back): "
if not defined CUSTOM_PY_RAW goto :bootstrap_menu
set "CUSTOM_PY=%CUSTOM_PY_RAW:"=%"
if not defined CUSTOM_PY goto :bootstrap_menu
call :probe_python "%CUSTOM_PY%"
if defined MSJR_PY goto :launch_installer
echo [FAIL] Not a compatible 64-bit Python 3.11+ executable: "%CUSTOM_PY%"
goto :bootstrap_menu

:install_winget
where winget <nul >nul 2>&1
if not errorlevel 1 goto :winget_available
echo [WARN] winget was not found on this system.
echo        Download Python 3.15 x64 from https://www.python.org/downloads/
echo        or choose [1] to select an existing Python installation manually.
goto :bootstrap_menu

:winget_available
set "DO_WINGET="
set /p "DO_WINGET=Install official Python 3.15 x64 using winget? [y/N]: "
if defined DO_WINGET set "DO_WINGET=%DO_WINGET: =%"
if /I "%DO_WINGET%"=="y" goto :run_winget
if /I "%DO_WINGET%"=="yes" goto :run_winget
echo [INFO] Python installation declined. Returning to options menu.
goto :bootstrap_menu

:run_winget
winget install -e --id Python.Python.3.15 --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto :winget_failed
call :discover_python
if defined MSJR_PY goto :launch_installer
echo [WARN] Installation finished, but no compatible Python was found yet. Try [3] Refresh or [1] Custom path.
goto :bootstrap_menu

:winget_failed
echo [WARN] winget installation did not complete cleanly.
echo        You can still choose [1] to select a custom Python executable.
goto :bootstrap_menu

:refresh_discovery
echo [INFO] Re-scanning for Python installations...
call :discover_python
if defined MSJR_PY goto :launch_installer
echo [WARN] Still no compatible Python 3.11+ (64-bit) interpreter detected.
goto :bootstrap_menu

:launch_installer
if not defined MSJR_PY goto :bootstrap_menu
if not exist "%MSJR_PY%" set "MSJR_PY="
if not defined MSJR_PY goto :bootstrap_menu
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
"%MSJR_PY%" "%MSJR_INSTALLER%" %*
set "EXIT_CODE=%ERRORLEVEL%"
exit /b %EXIT_CODE%

:parse_args
if "%~1"=="" goto :eof
if /I "%~1"=="--non-interactive" set "CLI_NONINTERACTIVE=1"
if /I "%~1"=="--yes" set "CLI_NONINTERACTIVE=1"
if /I "%~1"=="-y" set "CLI_NONINTERACTIVE=1"
if /I "%~1"=="--python" goto :arg_python
if /I "%~1"=="--instance" goto :arg_instance
shift
goto :parse_args

:arg_python
if not "%~2"=="" set "CLI_PYTHON=%~2"
if not "%~2"=="" shift
shift
goto :parse_args

:arg_instance
if not "%~2"=="" set "CLI_INSTANCE=%~2"
if not "%~2"=="" shift
shift
goto :parse_args

:discover_python
set "MSJR_PY="
set "MSJR_PY_IS315=0"

if defined CLI_PYTHON call :probe_python "%CLI_PYTHON%"
if "%MSJR_PY_IS315%"=="1" goto :eof

if "%MSJR_INSTALLER_SKIP_PY_AND_REGISTRY%"=="1" goto :skip_py_and_registry

where py <nul >nul 2>&1
if not errorlevel 1 (
    for /f "usebackq delims=" %%L in (`py -0p ^<nul 2^>nul`) do call :parse_py_launcher_line "%%L"
)
if "%MSJR_PY_IS315%"=="1" goto :eof

where pym <nul >nul 2>&1
if not errorlevel 1 (
    for /f "usebackq delims=" %%L in (`pym list --bare ^<nul 2^>nul`) do call :probe_python "%%~L"
)
if "%MSJR_PY_IS315%"=="1" goto :eof

for %%K in ("HKCU\SOFTWARE\Python" "HKLM\SOFTWARE\Python" "HKLM\SOFTWARE\WOW6432Node\Python") do (
    for /f "usebackq delims=" %%R in (`reg query %%~K /s ^<nul 2^>nul`) do call :parse_reg_line "%%R"
)
if "%MSJR_PY_IS315%"=="1" goto :eof

:skip_py_and_registry
if not defined LOCALAPPDATA goto :after_localappdata
if exist "%LOCALAPPDATA%\Programs\Python" (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\*") do call :probe_dir "%%~fD"
)
if exist "%LOCALAPPDATA%\Python" (
    for /d %%D in ("%LOCALAPPDATA%\Python\*") do (
        call :probe_dir "%%~fD"
        for /d %%S in ("%%~fD\*") do call :probe_dir "%%~fS"
    )
)
if exist "%LOCALAPPDATA%\Microsoft\WinGet\Packages" (
    for /d %%P in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Python*") do (
        call :probe_dir "%%~fP"
        for /d %%S in ("%%~fP\*") do call :probe_dir "%%~fS"
    )
)
if exist "%LOCALAPPDATA%\Microsoft\WindowsApps" (
    for %%F in ("%LOCALAPPDATA%\Microsoft\WindowsApps\python*.exe") do call :probe_python "%%~fF"
)
:after_localappdata
if "%MSJR_PY_IS315%"=="1" goto :eof

if not defined APPDATA goto :after_appdata_py
if exist "%APPDATA%\Python" (
    for /d %%D in ("%APPDATA%\Python\*") do (
        call :probe_dir "%%~fD"
        for /d %%S in ("%%~fD\*") do call :probe_dir "%%~fS"
    )
)
:after_appdata_py
if "%MSJR_PY_IS315%"=="1" goto :eof

if defined ProgramFiles (
    for /d %%D in ("%ProgramFiles%\Python*") do call :probe_dir "%%~fD"
)
if not defined ProgramFiles(x86) goto :after_pf86
for /d %%D in ("%ProgramFiles(x86)%\Python*") do call :probe_dir "%%~fD"
:after_pf86
if defined SystemDrive (
    for /d %%D in ("%SystemDrive%\Python*") do call :probe_dir "%%~fD"
)
if "%MSJR_PY_IS315%"=="1" goto :eof

for /f "usebackq delims=" %%P in (`where python ^<nul 2^>nul`) do call :probe_python "%%~fP"
for /f "usebackq delims=" %%P in (`where python3 ^<nul 2^>nul`) do call :probe_python "%%~fP"
if "%MSJR_PY_IS315%"=="1" goto :eof

if defined CLI_INSTANCE call :probe_instance "%CLI_INSTANCE%"
if not defined USERPROFILE goto :after_cf
if exist "%USERPROFILE%\curseforge\minecraft\Instances" (
    for /d %%I in ("%USERPROFILE%\curseforge\minecraft\Instances\*") do call :probe_instance "%%~fI"
)
:after_cf
if not defined APPDATA goto :eof
if exist "%APPDATA%\.minecraft" call :probe_instance "%APPDATA%\.minecraft"
if exist "%APPDATA%\PrismLauncher\instances" (
    for /d %%I in ("%APPDATA%\PrismLauncher\instances\*") do (
        call :probe_instance "%%~fI"
        if exist "%%~fI\.minecraft" call :probe_instance "%%~fI\.minecraft"
        if exist "%%~fI\minecraft" call :probe_instance "%%~fI\minecraft"
    )
)
if exist "%APPDATA%\ModrinthApp\profiles" (
    for /d %%I in ("%APPDATA%\ModrinthApp\profiles\*") do call :probe_instance "%%~fI"
)
goto :eof

:probe_dir
set "_dir=%~1"
if not defined _dir goto :eof
if "%_dir:~-1%"=="\" set "_dir=%_dir:~0,-1%"
if exist "%_dir%\python.exe" call :probe_python "%_dir%\python.exe"
goto :eof

:probe_instance
set "_inst=%~1"
if not defined _inst goto :eof
if "%_inst:~-1%"=="\" set "_inst=%_inst:~0,-1%"
if exist "%_inst%\minescript\config.txt" call :probe_minescript_config "%_inst%\minescript\config.txt"
if exist "%_inst%\config.txt" call :probe_minescript_config "%_inst%\config.txt"
if exist "%_inst%\minescript\msjr\venv\Scripts\python.exe" call :probe_python "%_inst%\minescript\msjr\venv\Scripts\python.exe"
if exist "%_inst%\msjr\venv\Scripts\python.exe" call :probe_python "%_inst%\msjr\venv\Scripts\python.exe"
for /d %%V in ("%_inst%\.venv*") do call :probe_python "%%~fV\Scripts\python.exe"
for /d %%V in ("%_inst%\minescript\.venv*") do call :probe_python "%%~fV\Scripts\python.exe"
goto :eof

:probe_minescript_config
set "_cfg=%~1"
if not defined _cfg goto :eof
for /f "usebackq tokens=1* delims==" %%A in (`findstr /r /i "^[ ]*python[ ]*=" "%_cfg%" ^<nul 2^>nul`) do call :probe_python_config_val "%%~B"
goto :eof

:probe_python_config_val
set "_cfgv=%~1"
if not defined _cfgv goto :eof
set "_cfgv=%_cfgv:"=%"
if not defined _cfgv goto :eof
set "_cfgv=%_cfgv:\\=\%"
call :probe_python "%_cfgv%"
goto :eof

:parse_py_launcher_line
set "_line=%~1"
if not defined _line goto :eof
echo %_line%| findstr /r /c:"[A-Za-z]:\\" >nul 2>&1
if errorlevel 1 goto :eof
for /f "tokens=1*" %%A in ("%_line%") do set "_rest=%%B"
if not defined _rest goto :eof
if "%_rest:~0,1%"=="*" (
    for /f "tokens=1*" %%C in ("%_rest%") do set "_rest=%%D"
)
if defined _rest call :probe_python "%_rest%"
goto :eof

:parse_reg_line
set "_reg=%~1"
if not defined _reg goto :eof
echo %_reg%| findstr /i "REG_SZ" >nul 2>&1
if errorlevel 1 goto :eof
for /f "tokens=1,2*" %%A in ("%_reg%") do (
    if /I "%%B"=="REG_SZ" (
        if /I "%%A"=="ExecutablePath" call :probe_python "%%~C"
        if /I "%%A"=="(Default)" if exist "%%~C\python.exe" call :probe_python "%%~C\python.exe"
    )
)
goto :eof

:probe_python
set "_cand=%~1"
if not defined _cand goto :eof
set "_cand=%_cand:"=%"
if not defined _cand goto :eof
if not exist "%_cand%" goto :eof
if exist "%_cand%\NUL" goto :eof
set "_ext="
set "_name="
set "_size="
for %%F in ("%_cand%") do (
    set "_ext=%%~xF"
    set "_name=%%~nF"
    set "_size=%%~zF"
    set "_cand=%%~fF"
)
if /I not "%_ext%"==".exe" goto :eof
if /I "%_name%"=="py" goto :eof
if "%_size%"=="0" goto :eof
if "%MSJR_PY_IS315%"=="1" goto :eof

set "_probe_ok="
set "_is315=0"
set "_probe_tmp=%TEMP%\msjr_probe_%RANDOM%.tmp"
"%_cand%" -c "import platform, sys; a = platform.architecture()[0]; ok = sys.version_info >= (3, 11) and '64' in a; print('MSJR_OK|' + ('3.15' if sys.version_info[:2] == (3, 15) else 'OK')) if ok else None" <nul >"%_probe_tmp%" 2>nul
set "_probe_line="
if exist "%_probe_tmp%" set /p "_probe_line="<"%_probe_tmp%"
if exist "%_probe_tmp%" del /q "%_probe_tmp%" >nul 2>&1
if "%_probe_line%"=="MSJR_OK|3.15" (
    set "_probe_ok=1"
    set "_is315=1"
)
if "%_probe_line%"=="MSJR_OK|OK" set "_probe_ok=1"
if not defined _probe_ok goto :eof

if defined MSJR_PY goto :maybe_upgrade_315
set "MSJR_PY=%_cand%"
set "MSJR_PY_IS315=%_is315%"
goto :eof

:maybe_upgrade_315
if "%MSJR_PY_IS315%"=="0" if "%_is315%"=="1" (
    set "MSJR_PY=%_cand%"
    set "MSJR_PY_IS315=1"
)
goto :eof
