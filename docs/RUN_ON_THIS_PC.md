# Run SAM Daybook on this PC

How to start this checkout for real, personal use from its own folder, with the `.venv` that is already here. Nothing below installs anything, makes a shortcut or starts with Windows unless you choose the optional steps.

All commands are for PowerShell, run in the app folder (the folder that holds this `docs` folder).

## Start it

```
.venv\Scripts\pythonw.exe -m daybook
```

That starts the real profile with no console window and opens the SAM Daybook window in Microsoft Edge. With a console, to see messages:

```
.venv\Scripts\python.exe -m daybook
```

Double-clicking `Start SAM Daybook.cmd` in the app folder does the same as the first command.

The first launch shows a card that asks for your name and offers `Documents\SAM Daybook` as the folder Claude reads (untick it to skip). To stop the app, use the ... menu at the bottom left, then Quit SAM Daybook. Closing the window alone leaves the server running, so the next start only opens a window.

## Where your data lives

This checkout has no `data` folder, so the real profile keeps everything outside the code:

| What | Where |
|---|---|
| Database | `%LOCALAPPDATA%\SAM Daybook\data\daybook.db` |
| Daily backups (newest 30) | `%LOCALAPPDATA%\SAM Daybook\data\backups\` |
| Logs | `%LOCALAPPDATA%\SAM Daybook\logs\app.log` |
| Markdown copies for Claude (only if you set the folder) | the folder you pick in Settings, Paths (`Documents\SAM Daybook` if you keep the suggestion) |
| Vendor notes files (only if you set a Vendors folder and turn on live sync) | one `<Vendor>_Notes.md` in each vendor folder |

Paste `%LOCALAPPDATA%\SAM Daybook` into File Explorer's address bar to open it. Updating or deleting the code folder never touches these. If you would rather keep the data beside the code, make an empty `data` folder in the app folder before the first start: the app then uses `data\` and `logs\` there (both are ignored by git).

The real profile listens on `http://127.0.0.1:8770`. If another program holds that port, the launcher tries the next nine.

## The demo, beside your real notes

```
.venv\Scripts\python.exe scripts\seed_demo.py --reset
.venv\Scripts\python.exe -m daybook --profile demo
```

The demo lives in `_demo\` in the app folder, listens on port 8791, and its window is titled "SAM Daybook (demo)". It shares nothing with the real profile, so both can run at once.

## Optional

- A desktop shortcut: `.venv\Scripts\python.exe -m daybook.shortcuts --desktop`
- Start at login: the switch in Settings, App (it adds a shortcut to your Startup folder, and removes it when turned off).
- Sources (renewals tracker, contract matrix, people file, Vendors folder): Settings, Paths. The README says what each one needs.

## Rebuild the environment

If `.venv` is ever lost (Python 3.12 is not on PATH on this PC; this is where it is installed):

```
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## Check that it works without opening your notes

```
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```

The tests use temp folders only and are blocked from the real profile.
