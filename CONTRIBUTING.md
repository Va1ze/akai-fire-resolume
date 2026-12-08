# Contributing

Issues and pull requests are welcome. For substantial changes, open an issue
first so the expected behavior can be discussed before implementation.

## Development setup

Use Python 3.12 on Windows. Create a virtual environment, install the runtime
dependencies, and run the tests:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

For packaging changes, also run `.\build.ps1`.

## Branch workflow

- `main` contains stable, releasable code.
- `develop` is the integration branch.
- Create feature branches from `develop`.
- Open pull requests targeting `develop`; wait for the test workflow to pass.
- Releases are made from `main` by pushing a version tag such as `v1.0.0`.

Keep pull requests focused and include tests for behavior changes. Update the
README when user-facing setup or controls change. Do not commit credentials,
local virtual environments, build output, or generated executables.
