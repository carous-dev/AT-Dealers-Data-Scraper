#!/usr/bin/env python3
"""Build a portable bundle for `main.py --vehicle_scraper`.

The bundle includes only the files needed by the vehicle scraper path and
adds cross-platform bootstrap scripts for Windows and macOS/Linux.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "dist" / "vehicle-scraper-portable"

# (source relative to repo root, destination relative to bundle root)
REQUIRED_FILES = [
    ("main.py", "main.py"),
    ("progress.py", "progress.py"),
    ("modules/__init__.py", "modules/__init__.py"),
    ("modules/vehicles_scraper.py", "modules/vehicles_scraper.py"),
    ("modules/vehicle_scraper_cli.py", "modules/vehicle_scraper_cli.py"),
    ("modules/urls.py", "modules/urls.py"),
    ("modules/processing.py", "modules/processing.py"),
    ("modules/browser.py", "modules/browser.py"),
]

DATA_FILES = [
    "data/post_coded_urls.json",
]

RUN_SH = """#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="${ROOT}/.venv"

if [ ! -d "${VENV_DIR}" ]; then
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"

python -m pip install --upgrade pip
python -m pip install -r "${ROOT}/requirements.txt"

python "${ROOT}/main.py" --vehicle_scraper "$@"
"""

RUN_BAT = """@echo off
setlocal EnableExtensions

set "ROOT=%~dp0"
set "VENV_DIR=%ROOT%.venv"
set "VENV_PY=%VENV_DIR%\\Scripts\\python.exe"

if not defined PYTHON_BIN (
  set "PYTHON_BIN=py"
)

if not exist "%VENV_PY%" (
  %PYTHON_BIN% -m venv "%VENV_DIR%" 2>nul
  if errorlevel 1 (
    python -m venv "%VENV_DIR%" || exit /b 1
  )
)

"%VENV_PY%" -m pip install --upgrade pip || exit /b 1
"%VENV_PY%" -m pip install -r "%ROOT%requirements.txt" || exit /b 1

"%VENV_PY%" "%ROOT%main.py" --vehicle_scraper %*
"""

README = """# Vehicle Scraper Portable Bundle

This package contains the code path used by:

`python main.py --vehicle_scraper`

## Included

- `main.py` entrypoint with `--vehicle_scraper`
- `modules/vehicles_scraper.py` runtime
- supporting modules imported by `main.py` in this path
- `data/post_coded_urls.json` input file
- cross-platform launcher scripts

## Quick Start

### Windows (PowerShell / CMD)

```bat
run_vehicle_scraper.bat --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

### macOS / Linux

```bash
chmod +x run_vehicle_scraper.sh
./run_vehicle_scraper.sh --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

If `--vehicle-url` is omitted, the scraper reads `data/post_coded_urls.json`.
Always wrap the URL in quotes so `&` query params are preserved.
The URL must be one continuous line (no newline breaks inside it).
Use `.bat` from CMD/PowerShell and `.sh` from Git Bash/WSL/macOS/Linux.

## Outputs

- `data/product_payloads.json`
- optional JSONL file if `--output <path>` is provided

## Optional integration hooks

Set these env vars only if you want post-processing outside this bundle:

- `VEHICLE_EXPORT_JSON_PATH`: copy `product_payloads.json` to this file
- `VEHICLE_TRANSFORM_SCRIPT`: JS script to run with Node.js
- `VEHICLE_TRANSFORM_CWD`: optional working directory for that script
"""


def _copy(src_rel: str, dst_rel: str, out_dir: Path) -> None:
    src = ROOT / src_rel
    dst = out_dir / dst_rel
    if not src.exists():
        raise FileNotFoundError(f"Required file not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _ensure_json_file(path: Path, default_obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return
    with path.open("w", encoding="utf-8") as fh:
        json.dump(default_obj, fh, ensure_ascii=False, indent=2)


def build_bundle(output_dir: Path, make_zip: bool = True) -> Path | None:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    for src_rel, dst_rel in REQUIRED_FILES:
        _copy(src_rel, dst_rel, output_dir)

    _copy("requirements.vehicle_scraper.txt", "requirements.txt", output_dir)

    for data_rel in DATA_FILES:
        source = ROOT / data_rel
        target = output_dir / data_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.exists():
            shutil.copy2(source, target)
        else:
            _ensure_json_file(target, [])

    _ensure_json_file(output_dir / "data" / "product_payloads.json", [])

    (output_dir / "run_vehicle_scraper.sh").write_text(RUN_SH, encoding="utf-8")
    (output_dir / "run_vehicle_scraper.bat").write_text(RUN_BAT, encoding="utf-8")
    (output_dir / "README.md").write_text(README, encoding="utf-8")

    try:
        os.chmod(output_dir / "run_vehicle_scraper.sh", 0o755)
    except Exception:
        pass

    if not make_zip:
        return None

    archive_base = str(output_dir)
    zip_path = shutil.make_archive(archive_base, "zip", root_dir=output_dir.parent, base_dir=output_dir.name)
    return Path(zip_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a portable vehicle scraper bundle.")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help=f"Output directory (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument("--no-zip", action="store_true", help="Skip creating the .zip archive")
    args = parser.parse_args()

    out_dir = Path(args.output).resolve()
    zip_path = build_bundle(out_dir, make_zip=not args.no_zip)
    print(f"Bundle created at: {out_dir}")
    if zip_path:
        print(f"Zip archive created at: {zip_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
