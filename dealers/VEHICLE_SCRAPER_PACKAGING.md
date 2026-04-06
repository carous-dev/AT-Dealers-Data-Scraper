# Vehicle Scraper Packaging

Build a portable bundle for the `--vehicle_scraper` path:

```bash
python tools/package_vehicle_scraper.py
```

This creates:

- `dist/vehicle-scraper-portable/`
- `dist/vehicle-scraper-portable.zip`

The bundle includes only the files required for:

```bash
python main.py --vehicle_scraper
```

## Run from source repository

Windows:

```bat
py main.py --vehicle_scraper --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

macOS/Linux:

```bash
python3 main.py --vehicle_scraper --headless --vehicle-url "https://www.autotrader.co.uk/cars/dealers/search?...&page=1"
```

If `--vehicle-url` is omitted, the scraper reads from `data/post_coded_urls.json`.
Always quote the full URL value so `&...` query params are passed as one argument.
Keep the URL on one line (no line breaks in the middle of query params).
Use `.bat` from CMD/PowerShell and use `.sh` from Git Bash/WSL/macOS/Linux.

## Optional environment variables

- `VEHICLE_SCRAPER_URL`: fallback single URL for non-interactive runs.
- `VEHICLE_PRODUCT_OUTPUT`: override default output file (`data/product_payloads.json`).
- `VEHICLE_EXPORT_JSON_PATH`: optional destination path to copy product payloads.
- `VEHICLE_TRANSFORM_SCRIPT`: optional JS script to run via Node.js after export.
- `VEHICLE_TRANSFORM_CWD`: optional working directory for the transform script.
