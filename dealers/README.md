# Dealers Vehicle Scraper Guide

This project supports the vehicle scraper flow behind:

`main.py --vehicle_scraper`

## What it does

- Reads dealer search URLs from `data/post_coded_urls.json` (or a single URL passed at runtime).
- Captures Autotrader gateway payloads and product payloads.
- Writes product payloads to `data/product_payloads.json`.

## Prerequisites

- Python 3.10+ (Windows, macOS, or Linux)
- Google Chrome installed

## Run from source

Windows (PowerShell/CMD):

```bat
py -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.vehicle_scraper.txt
py main.py --vehicle_scraper --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.vehicle_scraper.txt
python3 main.py --vehicle_scraper --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

If `--vehicle-url` is not provided, the scraper uses `data/post_coded_urls.json`.

## Build portable package

From this folder:

```bash
python3 tools/package_vehicle_scraper.py
```

Windows equivalent:

```bat
py tools\package_vehicle_scraper.py
```

Generated artifacts:

- `dist/vehicle-scraper-portable/`
- `dist/vehicle-scraper-portable.zip`

## Run portable package

Inside extracted `vehicle-scraper-portable`:

Windows:

```bat
run_vehicle_scraper.bat --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

macOS/Linux:

```bash
chmod +x run_vehicle_scraper.sh
./run_vehicle_scraper.sh --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

If you are in Git Bash/WSL, use `run_vehicle_scraper.sh` (not the `.bat` script).

## Optional environment variables

- `VEHICLE_SCRAPER_URL`: fallback single URL for non-interactive runs.
- `VEHICLE_PRODUCT_OUTPUT`: override output path (default: `data/product_payloads.json`).
- `VEHICLE_EXPORT_JSON_PATH`: optional copy destination for payload JSON.
- `VEHICLE_TRANSFORM_SCRIPT`: optional Node.js script to run after export.
- `VEHICLE_TRANSFORM_CWD`: optional working directory for transform script.

## Notes

- `--driver-path` can be used if you want to force a specific ChromeDriver binary.
- Selenium and webdriver-manager are the only required Python dependencies for this path.
- Always wrap `--vehicle-url` in quotes so query params (like `&radius=5`) stay intact.
- Keep the URL on one line (no line breaks in the middle of query params).
- `VEHICLE_SCRAPER_PACKAGING.md` contains the same packaging flow in focused form.
