"""Standalone CLI for the vehicle scraper.

This is intentionally minimal and cross-platform so it can be used in
portable bundles without depending on the broader main.py argument surface.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from modules.vehicles_scraper import run_vehicles_scraper


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Autotrader vehicle scraper.")
    parser.add_argument("--headless", action="store_true", help="Run Chrome in headless mode")
    parser.add_argument("--driver-path", help="Optional explicit chromedriver executable path")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between page navigations")
    parser.add_argument("--max-pages-fallback", type=int, default=10, help="Max pages when total pages cannot be inferred")
    parser.add_argument("--output", help="Optional JSONL file to append captured gateway payloads")
    parser.add_argument("--url", dest="single_url", help="Single dealer first-page URL (skip data/post_coded_urls.json)")
    parser.add_argument(
        "--product-output",
        default=str(Path("data") / "product_payloads.json"),
        help="JSON output path for captured product payloads",
    )
    parser.add_argument("--no-block-images", action="store_true", help="Do not block image requests")
    parser.add_argument("--no-block-css", action="store_true", help="Do not block CSS requests")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    output_jsonl = Path(args.output) if args.output else None
    product_output = Path(args.product_output) if args.product_output else None
    return run_vehicles_scraper(
        headless=bool(args.headless),
        driver_path=args.driver_path,
        use_webdriver_manager=True,
        delay_between=float(args.delay),
        max_pages_fallback=int(args.max_pages_fallback),
        output_jsonl=output_jsonl,
        single_url=args.single_url,
        product_output=product_output,
        block_images=not bool(args.no_block_images),
        block_css=not bool(args.no_block_css),
    )


if __name__ == "__main__":
    raise SystemExit(main())
