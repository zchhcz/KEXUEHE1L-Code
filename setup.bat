@echo off
rem KEXUEHE1LCode API configuration -- double-click to run.
rem Pure batch, no Python. Only writes .claude/settings.local.json (gitignored).
rem Keep this file ASCII-only: cmd.exe misparses CJK inside .bat files.
rem No chcp: default codepage handles ASCII output AND CJK in the project path.
setlocal
cd /d "%~dp0"

set "FMT="
set "APIKEY="
set "BASEURL="
set "MODEL="
set "USE_OPENAI="
set "DEFAULT_URL=https://api.anthropic.com"
set "DEFAULT_MODEL=claude-sonnet-5"

echo.
echo ==================================================
echo   KEXUEHE1LCode API Configuration
echo ==================================================
echo.
echo Select API format:
echo   1) Anthropic (default)
echo   2) OpenAI-compatible
set /p "FMT=Enter choice [1]: "
if "%FMT%"=="" set "FMT=1"

if "%FMT%"=="2" (
    set "USE_OPENAI=1"
    set "DEFAULT_URL=https://api.openai.com/v1"
    set "DEFAULT_MODEL=gpt-4o"
)

echo.
set /p "APIKEY=API Key: "
if "%APIKEY%"=="" (
    echo [!] API Key is required. Aborting.
    echo.
    pause
    exit /b 1
)

set /p "BASEURL=Base URL [%DEFAULT_URL%]: "
if "%BASEURL%"=="" set "BASEURL=%DEFAULT_URL%"

set /p "MODEL=Model [%DEFAULT_MODEL%]: "
if "%MODEL%"=="" set "MODEL=%DEFAULT_MODEL%"

if not exist ".claude" mkdir ".claude"
set "F=.claude\settings.local.json"
> "%F%" echo {
>> "%F%" echo "env": {
>> "%F%" echo "KEXUEHE1L_API_KEY": "%APIKEY%",
>> "%F%" echo "KEXUEHE1L_BASE_URL": "%BASEURL%",
if "%USE_OPENAI%"=="1" (
    >> "%F%" echo "KEXUEHE1L_MODEL": "%MODEL%",
    >> "%F%" echo "KEXUEHE1L_USE_OPENAI": "1"
) else (
    >> "%F%" echo "KEXUEHE1L_MODEL": "%MODEL%"
)
>> "%F%" echo }
>> "%F%" echo }

echo.
echo [OK] Written to %F%
echo.
echo Next: run  python -m ccp
echo.
pause
endlocal
