@echo off
rem Set up SAM Daybook on this PC, with no admin rights, from a drive or from the folder a downloaded .zip was
rem extracted to. First robocopy copies the SAM Daybook folder beside this file to
rem %LOCALAPPDATA%\Programs\SAM Daybook.setup: while the drive or the extracted folder is the source only cmd and
rem robocopy run, both part of Windows, and nothing is written there. Then the installer in that copy
rem (daybook\install.py) puts SAM Daybook in %LOCALAPPDATA%\Programs\SAM Daybook, adds its desktop and Start menu
rem icons and starts it. It runs from the .setup folder because Windows cannot rename a folder while a program
rem inside it runs, and the .setup folder is removed when it is done. Notes stay in %LOCALAPPDATA%\SAM Daybook;
rem Set up never copies them.
rem robocopy is named by its full path: a double-click starts in the folder of this file (the drive or the
rem extracted folder), and cmd would run a program of that name found there before the one in Windows.
rem Arguments pass through to the installer, for example: "Set up SAM Daybook.cmd" --no-shortcuts --no-start
setlocal
echo Setting up SAM Daybook on this PC.
if "%LOCALAPPDATA%"=="" goto no_local_app_data
if not exist "%LOCALAPPDATA%\" goto no_local_app_data
if not exist "%~dp0SAM Daybook\runtime\python.exe" goto no_app_folder
rem robocopy /MIR deletes whatever else is in the .setup folder, and the folder is removed at the end, so one
rem that is there already is used only when an earlier Set up left it: not a link (robocopy would empty the
rem folder it points at), no data folder with notes, and the installer in it. The attributes cmd reads for a
rem link (a junction too) hold an l.
for %%A in ("%LOCALAPPDATA%\Programs\SAM Daybook.setup") do set "DAYBOOK_ATTR=[%%~aA]"
set "DAYBOOK_WHY=a link to another folder"
if not "%DAYBOOK_ATTR:l=%"=="%DAYBOOK_ATTR%" goto setup_not_ours
set "DAYBOOK_WHY=a folder with notes in it"
if exist "%LOCALAPPDATA%\Programs\SAM Daybook.setup\data\" goto setup_not_ours
set "DAYBOOK_WHY=a folder Set up did not make"
if exist "%LOCALAPPDATA%\Programs\SAM Daybook.setup\" if not exist "%LOCALAPPDATA%\Programs\SAM Daybook.setup\daybook\install.py" goto setup_not_ours
"%SystemRoot%\System32\robocopy.exe" "%~dp0SAM Daybook" "%LOCALAPPDATA%\Programs\SAM Daybook.setup" /MIR /R:2 /W:1 /NJH /NJS /NP /NFL /NDL
set "DAYBOOK_CODE=%errorlevel%"
if %DAYBOOK_CODE% GEQ 8 goto copy_failed
"%LOCALAPPDATA%\Programs\SAM Daybook.setup\runtime\python.exe" -m daybook.install --source "%LOCALAPPDATA%\Programs\SAM Daybook.setup" %*
set "DAYBOOK_CODE=%errorlevel%"
rem runtime\ goes first and the rest only once it is gone, so a removal cut short (the window closed, a file
rem held open) still leaves daybook\install.py, and the next Set up knows the folder as one it left.
rmdir /s /q "%LOCALAPPDATA%\Programs\SAM Daybook.setup\runtime"
if not exist "%LOCALAPPDATA%\Programs\SAM Daybook.setup\runtime\" rmdir /s /q "%LOCALAPPDATA%\Programs\SAM Daybook.setup"
if not "%DAYBOOK_CODE%"=="0" goto stop
pause >nul
exit /b 0

:stop
pause
exit /b %DAYBOOK_CODE%

:setup_not_ours
rem Delayed expansion prints the path as it is, even when a user name has & or ( ) in it.
setlocal EnableDelayedExpansion
echo Set up will not install into !LOCALAPPDATA!\Programs\SAM Daybook: it is next to !LOCALAPPDATA!\Programs\SAM Daybook.setup, !DAYBOOK_WHY!.
endlocal
pause
exit /b 1

:copy_failed
echo Set up could not copy SAM Daybook to this PC (robocopy error %DAYBOOK_CODE%). Your notes were not changed. Try again, or download SAM Daybook again.
rmdir /s /q "%LOCALAPPDATA%\Programs\SAM Daybook.setup\runtime" 2>nul
if not exist "%LOCALAPPDATA%\Programs\SAM Daybook.setup\runtime\" rmdir /s /q "%LOCALAPPDATA%\Programs\SAM Daybook.setup" 2>nul
pause
exit /b 1

:no_app_folder
echo Set up did not finish: the SAM Daybook folder beside it is missing or incomplete. Your existing copy and your notes were not changed. If you opened Set up from a .zip file, extract the whole .zip file first.
pause
exit /b 1

:no_local_app_data
echo Set up did not finish: the LOCALAPPDATA folder was not found. Your existing copy and your notes were not changed. Ask whoever supports this PC.
pause
exit /b 1
