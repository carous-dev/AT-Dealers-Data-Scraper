"""Location helper module.

This module provides a small CLI entrypoint `run_location(args)` which reads a
`location.json` file (by default `data/location.json`) and writes a simple list
of URLs to `data/post_coded_urls.json` (or to the path provided by `--output`).

Usage (from main.py):
    py main.py --location

The function accepts the same `args` object returned by argparse in main.py and
respects `args.input` and `args.output` when provided.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
import time
import json as _json
from pathlib import Path
import base64
import gzip

logger = logging.getLogger(__name__)


def _default_data_dir() -> Path:
    # data directory is two levels up from this module (project root / data)
    return Path(__file__).parent.parent / "data"


def _read_location_file(path: Path) -> Optional[List[Any]]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as e:
        logger.exception("Failed to read location file %s: %s", path, e)
        return None


def _open_urls_in_browser_local(
    urls: List[str],
    headless: bool = False,
    delay_between: float = 2.0,
    user_agent: Optional[str] = None,
    block_images: bool = False,
    intercept_url_substrings: Optional[List[str]] = None,
    intercept_timeout: float = 8.0,
    log_responses: bool = False,
) -> None:
    """Lightweight browser opener used only by the location helper.

    This function lazily imports Selenium and attempts to start a Chrome
    WebDriver, visits each URL in `urls` (simple sequential navigation),
    and quits the driver. It's intentionally small compared to the
    full `_open_urls_in_browser` in `main.py`.
    """
    if not urls:
        logger.info("No urls to open (empty list)")
        return

    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except Exception as e:
        logger.error("selenium is required to open URLs from location helper: %s", e)
        raise

    options = Options()
    # modern headless mode flag for newer Chrome; fall back if not supported
    try:
        if headless:
            options.add_argument("--headless=new")
    except Exception:
        if headless:
            options.add_argument("--headless")
    # common helpful flags
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    if user_agent:
        try:
            options.add_argument(f"--user-agent={user_agent}")
        except Exception:
            pass

    # If caller requested interception, enable performance logging so we can
    # read CDP/Network events from the performance log.
    try:
        if intercept_url_substrings:
            options.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    except Exception:
        pass

    # Try to find a webdriver via webdriver-manager if available; otherwise
    # rely on chromedriver being present on PATH or provided by the user env.
    service = None
    try:
        from webdriver_manager.chrome import ChromeDriverManager
        service = Service(ChromeDriverManager().install())
    except Exception:
        try:
            service = Service()
        except Exception:
            service = None

    driver = None
    try:
        if service:
            driver = webdriver.Chrome(service=service, options=options)
        else:
            driver = webdriver.Chrome(options=options)
    except Exception:
        logger.exception("Failed to start Chrome WebDriver: %s", sys.exc_info()[1])
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        raise

    def _capture_matching_responses_local(driver, substrings: List[str], timeout: float = 8.0, log_responses: bool = False, wait_for_response: bool = False, poll_interval: float = 0.5):
        """Local adaptation of main._capture_matching_responses.

        Scan Chrome performance logs and CDP to capture response bodies whose URL contains any of substrings.
        Returns a list of capture dicts similar to the main helper.
        """
        found = []
        deadline = time.time() + timeout
        seen_request_ids = set()

        try:
            driver.execute_cdp_cmd("Network.enable", {})
        except Exception:
            pass

        poll = float(poll_interval or 0.5)
        if wait_for_response:
            poll = min(poll, 0.1)

        while time.time() < deadline:
            try:
                logs = driver.get_log("performance")
            except Exception:
                logs = []

            pending = {}
            for entry in logs:
                try:
                    msg = json.loads(entry.get("message", "{}"))
                    payload = msg.get("message") or {}
                    method = payload.get("method")
                    params = payload.get("params") or {}
                    if method == "Network.responseReceived":
                        response = params.get("response") or {}
                        url = response.get("url", "")
                        request_id = params.get("requestId")
                        status = response.get("status")
                        explicit_match = False
                        try:
                            explicit_match = bool(substrings and any(s in url for s in substrings))
                        except Exception:
                            explicit_match = False
                        fallback_candidate = False
                        if wait_for_response:
                            try:
                                low = str(url or "").lower()
                                if "/at-gateway" in low and \
                                   "opname=searchresultslistingsgridquery" in low and \
                                   "opname=searchresultsfacetswithgroupsquery" in low:
                                    fallback_candidate = True
                            except Exception:
                                fallback_candidate = False
                        if explicit_match or fallback_candidate:
                            if request_id not in pending:
                                pending[request_id] = {"url": url, "status": status, "tried": 0}
                            try:
                                res = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
                                raw_body = res.get("body", "")
                                is_b64 = bool(res.get("base64Encoded"))
                                decoded_text = None
                                if is_b64 and raw_body:
                                    try:
                                        decoded_bytes = base64.b64decode(raw_body)
                                        try:
                                            decompressed = gzip.decompress(decoded_bytes)
                                            decoded_text = decompressed.decode("utf-8", errors="replace")
                                        except Exception:
                                            try:
                                                decoded_text = decoded_bytes.decode("utf-8", errors="replace")
                                            except Exception:
                                                decoded_text = None
                                    except Exception:
                                        decoded_text = None
                                else:
                                    try:
                                        decoded_text = str(raw_body)
                                    except Exception:
                                        decoded_text = None
                            except Exception:
                                raw_body = ""
                            if wait_for_response:
                                accepted = False
                                if decoded_text:
                                    if explicit_match:
                                        accepted = True
                                    else:
                                        low = decoded_text.lower()
                                        if "fpalink" in low or "searchresults" in low or "listings" in low:
                                            accepted = True
                                if accepted and request_id not in seen_request_ids:
                                    seen_request_ids.add(request_id)
                                    found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body, "decoded": decoded_text}
                                    found.append(found_item)
                                    if log_responses:
                                        logger.info("Captured response for %s: %s", url, (decoded_text or '')[:1000])
                                else:
                                    try:
                                        pending[request_id]["tried"] += 1
                                    except Exception:
                                        pass
                            else:
                                if request_id not in seen_request_ids:
                                    seen_request_ids.add(request_id)
                                    found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body}
                                    if decoded_text is not None:
                                        found_item["decoded"] = decoded_text
                                    found.append(found_item)
                    elif method == "Network.loadingFinished":
                        request_id = params.get("requestId")
                        if request_id in pending and request_id not in seen_request_ids:
                            meta = pending.get(request_id) or {}
                            url = meta.get("url") or ""
                            status = meta.get("status")
                            try:
                                res = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
                                raw_body = res.get("body", "")
                                is_b64 = bool(res.get("base64Encoded"))
                                decoded_text = None
                                if is_b64 and raw_body:
                                    try:
                                        decoded_bytes = base64.b64decode(raw_body)
                                        try:
                                            decompressed = gzip.decompress(decoded_bytes)
                                            decoded_text = decompressed.decode("utf-8", errors="replace")
                                        except Exception:
                                            try:
                                                decoded_text = decoded_bytes.decode("utf-8", errors="replace")
                                            except Exception:
                                                decoded_text = None
                                    except Exception:
                                        decoded_text = None
                                else:
                                    try:
                                        decoded_text = str(raw_body)
                                    except Exception:
                                        decoded_text = None
                            except Exception:
                                raw_body = ""
                            if wait_for_response:
                                if decoded_text:
                                    if request_id not in seen_request_ids:
                                        seen_request_ids.add(request_id)
                                        found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body, "decoded": decoded_text}
                                        found.append(found_item)
                                        if log_responses:
                                            logger.info("Captured response for %s: %s", url, (decoded_text or '')[:1000])
                            else:
                                if request_id not in seen_request_ids:
                                    seen_request_ids.add(request_id)
                                    found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body}
                                    if decoded_text is not None:
                                        found_item["decoded"] = decoded_text
                                    found.append(found_item)
                except Exception:
                    continue

            if found:
                break
            time.sleep(poll)

        return found

    try:
        for i, u in enumerate(urls, start=1):
            try:
                logger.info("[%d/%d] Opening: %s", i, len(urls), u)
                driver.get(u)
            except Exception:
                logger.debug("Driver.get failed for %s: %s", u, sys.exc_info()[1])
            # If interception requested, attempt to capture relevant responses
            try:
                if intercept_url_substrings:
                    caps = _capture_matching_responses_local(driver, intercept_url_substrings, timeout=intercept_timeout, log_responses=log_responses, wait_for_response=True)
                    if caps:
                        for c in caps:
                            # log only the specific at-gateway SearchResults payloads
                            url = c.get("url") or ""
                            low = str(url).lower()
                            if "/at-gateway" in low and "opname=searchresultslistingsgridquery" in low and "opname=searchresultsfacetswithgroupsquery" in low:
                                body = c.get("decoded") or c.get("body") or ""
                                # Print to stdout immediately as requested
                                try:
                                    print(json.dumps({"captured_url": url, "body": (body if isinstance(body, str) else str(body))}, ensure_ascii=False))
                                except Exception:
                                    try:
                                        print(url)
                                    except Exception:
                                        pass
            except Exception:
                logger.debug("Interception/capture failed for %s: %s", u, sys.exc_info()[1])
            # simple pause between navigations (allow JS to run)
            try:
                time.sleep(max(0.0, float(delay_between or 0.0)))
            except Exception:
                pass
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def run_location(args) -> int:
    """Read a JSON file of post-coded URLs, deduplicate and write output.

    Behavior:
    - If `args.input` is provided, use it as the input path (file or path).
    - Otherwise use the default data file: <project>/data/post_coded_urls.json
    - If `args.output` is provided, write deduplicated list there; otherwise
      overwrite the input file.
    - Returns 0 on success, non-zero on error.
    """
    logger.info("Running location helper module: deduplicate post-coded URLs")

    # Resolve input path
    input_arg = getattr(args, "input", None)
    if input_arg:
        input_path = Path(input_arg)
    else:
        input_path = _default_data_dir() / "post_coded_urls.json"

    # Resolve output path
    output_arg = getattr(args, "output", None)
    if output_arg:
        output_path = Path(output_arg)
    else:
        output_path = input_path

    logger.debug("Input path: %s", input_path)
    logger.debug("Output path: %s", output_path)

    if not input_path.exists():
        logger.error("Input file does not exist: %s", input_path)
        print(f"Input file does not exist: {input_path}")
        return 1

    try:
        with input_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as e:
        logger.exception("Failed to read input JSON %s: %s", input_path, e)
        print(f"Failed to read input JSON {input_path}: {e}")
        return 2

    if not isinstance(data, list):
        logger.error("Expected a JSON list in %s", input_path)
        print(f"Expected a JSON list in {input_path}")
        return 3

    # Deduplicate preserving order
    seen = set()
    deduped = []
    for item in data:
        # Use the raw item as set key — this works for strings and simple JSON-serializable types.
        # If item is unhashable (e.g. dict), use its json representation as a fallback key.
        try:
            key = item if isinstance(item, (str, int, float, bool, type(None))) else json.dumps(item, sort_keys=True)
        except Exception:
            key = repr(item)

        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    removed = len(data) - len(deduped)
    if removed == 0:
        # No duplicates found — report but continue so callers that asked
        # to open the URLs (args.location_open) still get a chance to do so.
        print(f"No duplicates found in {input_path} (count={len(data)})")
        logger.info("No duplicates found")
    else:
        # Write output only when we actually removed duplicates.
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with output_path.open("w", encoding="utf-8") as fh:
                json.dump(deduped, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
        except Exception as e:
            logger.exception("Failed to write output JSON %s: %s", output_path, e)
            print(f"Failed to write output JSON {output_path}: {e}")
            return 4

    # Optionally, after writing deduplicated URLs, open them in the browser
    # when the caller asked for it (main.py sets args.location_open = True).
    if getattr(args, "location_open", False):
        try:
            # Import main lazily to avoid circular import at module-import time.
            import main as _main

            # Use the deduplicated list we just wrote
            urls_to_open = deduped if isinstance(deduped, list) else []

            intercept_subs = None
            if getattr(args, "intercept", False):
                # Target the Autotrader gateway endpoint; we'll use a strict
                # fallback check inside the capture helper to require both opname
                # parameters present in the query string.
                intercept_subs = ["/at-gateway", "SearchResultsListingsGridQuery", "SearchResultsFacetsWithGroupsQuery"]

            # Call the local, lightweight browser opener. Wrap in try/except so
            # the deduplication still succeeds even if navigation fails.
            try:
                _open_urls_in_browser_local(
                    urls_to_open,
                    headless=getattr(args, "headless", False),
                    delay_between=getattr(args, "delay", 2.0),
                    user_agent=getattr(args, "user_agent", None),
                    block_images=False,
                    intercept_url_substrings=intercept_subs,
                    intercept_timeout=getattr(args, "intercept_timeout", 8.0),
                    log_responses=getattr(args, "log_responses", False),
                )
            except Exception as e:
                # Log and re-raise below to use the existing error handling
                raise
        except Exception as e:
            logger.exception("Failed to open urls after dedupe: %s", e)
            print(f"Failed to open urls: {e}")
            return 5

    print(f"Deduplicated {input_path}: removed {removed}, wrote {len(deduped)} items to {output_path}")
    logger.info("Deduplication complete: removed %d items", removed)
    return 0
