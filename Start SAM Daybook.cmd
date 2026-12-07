@echo off
rem Start SAM Daybook with pythonw.exe, so no console window stays open: runtime\pythonw.exe in this
rem folder when the copy carries its own Python (USB and installed copies), else .venv\Scripts\pythonw.exe
rem (a developer copy). Every path starts at this file's folder, so it runs from any current folder.
rem Arguments pass through, for example: "Start SAM Daybook.cmd" --profile acceptance
setlocal
if not exist "%~dp0daybook\__main__.py" goto no_code
set "DAYBOOK_PYTHONW=%~dp0runtime\pythonw.exe"
if not exist "%DAYBOOK_PYTHONW%" set "DAYBOOK_PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%DAYBOOK_PYTHONW%" goto no_python
start "" /D "%~dp0" "%DAYBOOK_PYTHONW%" -m daybook %*
exit /b

:no_code
echo SAM Daybook cannot start: its files are missing. If you opened it from a .zip file, extract the whole folder first.
pause
exit /b 1

:no_python
echo SAM Daybook cannot start: its runtime folder is missing. Run Set up SAM Daybook again.
pause
exit /b 1
