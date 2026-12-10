# AGENTS.md — Repository Guidelines for AkaiFire

Project: Akai Fire → Resolume bridge (Python). Core modules: `bridge.py` (main logic), `config.py`, `midi.py`, `osc.py`, `grid.py`, `clip_colors.py` (cyclic color variant switcher), `resolume_api.py`, `resolume_websocket.py`, `main.py` (entry point).

## 1. Ambiguous Tasks
- If a task is ambiguous or has multiple valid approaches, ask 2–3 short, jargon-free clarifying questions first and wait for the user's answer. Do not assume requirements silently.

## 2. File Editing
- Before editing any file, always call `read` first to inspect the exact current lines and indentation; never apply patches from memory.

## 3. `color_variants/` Directory
- `color_variants/` contains active modes for cyclic color extraction switching by ID (triggered by the Browser button on Akai Fire; see `clip_colors.py` and `color_variants/README.md`).
- Never delete these files, and never change their order, filenames, or IDs without an explicit request from the user.

## 4. Automated Tests & Reporting
- After making code changes, run the automated tests yourself and provide a brief summary **in Russian** (what was changed and test results).
- Run from the repository root:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 5. Python Environment
- NEVER use the global Windows `python` or `pip`. For all script executions, tests, and package installations, strictly use `.venv` (`.venv\Scripts\python.exe`, `.venv\Scripts\pip.exe`).
- Exception: building the `.exe` via `build.ps1` — the script manages its own isolated `.venv-build` environment. Do not replace it with global Python or run PyInstaller manually.

## 6. Line Endings
- All text files must use LF (`\n`) line endings only (enforced in `.vscode/settings.json` and `.gitattributes`). Do not convert files to CRLF.
