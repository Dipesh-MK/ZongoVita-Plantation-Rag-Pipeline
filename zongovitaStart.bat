@echo off
REM ============================================================================
REM ZongoVita Unified Multi-Service Launcher for Windows (zongovitaStart.bat)
REM ============================================================================
setlocal
set "SCRIPT_DIR=%~dp0"

if exist "%SCRIPT_DIR%pdf-qa-pipeline\zongovita\Scripts\python.exe" (
    set "PYTHON_BIN=%SCRIPT_DIR%pdf-qa-pipeline\zongovita\Scripts\python.exe"
) else if exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
    set "PYTHON_BIN=%SCRIPT_DIR%.venv\Scripts\python.exe"
) else if exist "%SCRIPT_DIR%venv\Scripts\python.exe" (
    set "PYTHON_BIN=%SCRIPT_DIR%venv\Scripts\python.exe"
) else (
    set "PYTHON_BIN=python"
)

"%PYTHON_BIN%" "%SCRIPT_DIR%start_zongovita.py" %*
endlocal
