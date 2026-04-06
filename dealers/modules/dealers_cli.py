"""Lightweight dealers runner.

This module implements `run_dealers(args=None)` which reads
`data/dealer_urls.json`, extracts dealer ids from profile URLs (or
falls back to capturing network responses), builds stock URLs and
navigates to them. After reaching a stock page it enriches the dealer by
visiting the first vehicle, capturing product-page API responses and
extracting contact details which are persisted to
`data/dealer_contacts.csv`. Processed dealer ids are recorded in
`data/progress.json` (or via the `ProgressTracker` helper when
available).

This file intentionally uses the helpers implemented in `main.py` when
available (capture, extraction, normalization) to avoid duplicating
complex logic.
"""
from __future__ import annotations

from pathlib import Path
import json
import logging
import sys
import re
from typing import Optional
import time
import base64
import gzip
import csv

logger = logging.getLogger(__name__)


def _dealer_urls_path() -> Path:
    return Path(__file__).resolve().parents[1] / "data" / "dealer_urls.json"


def _ensure_list(obj):
    return obj if isinstance(obj, list) else []


def _local_capture_at_graphql(drv, substrs, timeout=8.0):
    """Fallback CDP capture that polls performance logs and returns decoded bodies.

    Returns a list of dicts: {'url': ..., 'body': ...}
    """
    found = []
    deadline = time.time() + (timeout or 8.0)
    seen = set()
    try:
        try:
            drv.execute_cdp_cmd("Network.enable", {})
        except Exception:
            pass

        while time.time() < deadline:
            try:
                logs = drv.get_log("performance")
            except Exception:
                logs = []

            for entry in logs:
                try:
                    msg = json.loads(entry.get("message", "{}"))
                    payload = msg.get("message") or {}
                    method = payload.get("method")
                    params = payload.get("params") or {}
                except Exception:
                    continue

                if method == "Network.responseReceived":
                    try:
                        resp = params.get("response") or {}
                        url = resp.get("url", "")
                    except Exception:
                        url = ""
                    if any(s in url for s in (substrs or [])):
                        rid = params.get("requestId")
                        if not rid or rid in seen:
                            continue
                        try:
                            res = drv.execute_cdp_cmd("Network.getResponseBody", {"requestId": rid})
                        except Exception:
                            continue
                        raw_body = res.get("body", "")
                        is_b64 = bool(res.get("base64Encoded"))
                        decoded = raw_body
                        if is_b64 and raw_body:
                            try:
                                b = base64.b64decode(raw_body)
                                try:
                                    d = gzip.decompress(b)
                                    decoded = d.decode("utf-8", errors="replace")
                                except Exception:
                                    decoded = b.decode("utf-8", errors="replace")
                            except Exception:
                                decoded = raw_body
                        found.append({"url": url, "body": decoded})
                        seen.add(rid)

                elif method == "Network.loadingFinished":
                    rid = params.get("requestId")
                    if not rid or rid in seen:
                        continue
                    try:
                        res = drv.execute_cdp_cmd("Network.getResponseBody", {"requestId": rid})
                    except Exception:
                        continue
                    raw_body = res.get("body", "")
                    is_b64 = bool(res.get("base64Encoded"))
                    decoded = raw_body
                    if is_b64 and raw_body:
                        try:
                            b = base64.b64decode(raw_body)
                            try:
                                d = gzip.decompress(b)
                                decoded = d.decode("utf-8", errors="replace")
                            except Exception:
                                decoded = b.decode("utf-8", errors="replace")
                        except Exception:
                            decoded = raw_body
                    found.append({"url": params.get("requestId"), "body": decoded})
                    seen.add(rid)

            if found:
                break
            time.sleep(0.2)
    except Exception:
        pass
    return found


def run_dealers(args=None) -> int:
    """Main entry: process dealer URLs, navigate to stock pages and enrich.

    Returns exit code (0 ok, non-zero error).
    """
    try:
        urls_path = _dealer_urls_path()
        if not urls_path.exists():
            logger.error("Expected URL file not found: %s", urls_path)
            return 2

        with urls_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)

        urls = _ensure_list(data)
        if not urls:
            logger.warning("URL file %s is empty or not a list", urls_path)
            return 3

        logger.info("Loaded %d urls from %s", len(urls), urls_path)

        # start driver using helper in main.py
        try:
            from main import connect_chrome_driver
        except Exception:
            try:
                from ..main import connect_chrome_driver  # type: ignore
            except Exception:
                logger.exception("Could not import connect_chrome_driver from main")
                return 4

        headless = bool(getattr(args, "headless", True))
        driver_path = getattr(args, "driver_path", None) if args is not None else None

        try:
            driver = connect_chrome_driver(headless=headless, driver_path=driver_path, enable_performance_logging=True)
        except Exception as e:
            logger.exception("Failed to start Chrome WebDriver: %s", e)
            return 5

        visited = 0
        for i, u in enumerate(urls, start=1):
            try:
                logger.info("[%d/%d] Processing url: %s", i, len(urls), u)

                # extract dealer id from last path segment digits
                dealer_id = None
                try:
                    from urllib.parse import urlparse

                    parsed = urlparse(u)
                    path = (parsed.path or "").rstrip("/")
                    last_seg = path.split("/")[-1] if path else ""
                    m = re.search(r"(\d+)$", last_seg)
                    if m:
                        dealer_id = m.group(1)
                    else:
                        all_nums = re.findall(r"(\d+)", u)
                        if all_nums:
                            dealer_id = all_nums[-1]
                except Exception:
                    dealer_id = None

                # build stock url and navigate
                stock_url = None
                if dealer_id:
                    # early-exit if this dealer is already processed (progress.json)
                    try:
                        ppath = Path(__file__).resolve().parents[1] / 'data' / 'progress.json'
                        processed_set = set()
                        if ppath.exists():
                            try:
                                with open(ppath, 'r', encoding='utf-8') as pf:
                                    pobj = json.load(pf) or {}
                                _ids = pobj.get('processed_ids') or pobj.get('processedIds') or pobj.get('processed') or []
                                if isinstance(_ids, (list, tuple, set)):
                                    processed_set = set(map(str, _ids))
                            except Exception:
                                processed_set = set()
                        if str(dealer_id) in processed_set:
                            logger.info("Dealer %s already processed (progress.json); skipping", dealer_id)
                            continue
                    except Exception:
                        # if anything goes wrong reading progress, proceed
                        pass
                    try:
                        import main as _main
                        build_stock = getattr(_main, '_build_stock_url', None)
                        normalize_postcode = getattr(_main, '_normalize_postcode_from_url', None)
                    except Exception:
                        build_stock = None
                        normalize_postcode = None

                    postcode_norm = ''
                    try:
                        if normalize_postcode:
                            postcode_norm = normalize_postcode(u) or ''
                    except Exception:
                        postcode_norm = ''
                    if not postcode_norm:
                        postcode_norm = 'HP41QU'

                    if build_stock:
                        try:
                            stock_url = build_stock(postcode_norm.replace(' ', ''), str(dealer_id))
                        except Exception:
                            stock_url = None
                    if not stock_url:
                        stock_url = (
                            "https://www.autotrader.co.uk/cars/retailer/stock?"
                            + "advertising-location=at_cars&advertising-location=at_profile_cars"
                            + "&onesearchad=Used&onesearchad=Nearly%20New&onesearchad=New"
                            + f"&postcode={postcode_norm.replace(' ', '')}&retailerId={dealer_id}&sort=price-asc"
                        )

                    logger.info("Navigating to stock url for dealer %s -> %s", dealer_id, stock_url)
                    try:
                        driver.get(stock_url)
                        time.sleep(1.0)
                    except Exception:
                        logger.exception("Failed to navigate to stock url %s", stock_url)

                    # enrichment: click first vehicle, capture product-page responses and persist contact CSV
                    try:
                        def _enrich_and_persist(drv, dealer_id_str: str, stock_url_in: str):
                            # lazy helpers
                            try:
                                import main as _main
                            except Exception:
                                _main = None
                            capture_fn = getattr(_main, '_capture_matching_responses', None) if _main else None
                            extract_contact = getattr(_main, '_extract_contact_from_payload', None) if _main else None
                            normalize_contact = getattr(_main, '_normalize_contact_for_csv', None) if _main else None
                            csv_fields = getattr(_main, 'CSV_FIELDS', None) if _main else None
                            data_path_fn = getattr(_main, '_data_path', None) if _main else None

                            # attempt to click first vehicle (carousel or exact xpath)
                            try:
                                from selenium.webdriver.common.by import By
                                from selenium.webdriver.support.ui import WebDriverWait
                                from selenium.webdriver.support import expected_conditions as EC
                            except Exception:
                                By = None
                                WebDriverWait = None
                                EC = None

                            clicked = False
                            if By is not None and WebDriverWait is not None and EC is not None:
                                try:
                                    wait = WebDriverWait(drv, 8)
                                    try:
                                        carousel = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, '[data-testid="carousel-images"]')))
                                        a_el = carousel.find_element(By.TAG_NAME, 'a')
                                        drv_exec = getattr(drv, 'execute_script', None)
                                        if drv_exec:
                                            drv_exec("arguments[0].scrollIntoView({block:'center'});", a_el)
                                            drv_exec("arguments[0].click();", a_el)
                                            clicked = True
                                    except Exception:
                                        try:
                                            xpath_first_vehicle = "/html/body/div[3]/main/article/section/div/div/ul[1]/li[1]/div/div[1]/div[1]/div[2]/a[1]"
                                            el = wait.until(EC.presence_of_element_located((By.XPATH, xpath_first_vehicle)))
                                            drv_exec = getattr(drv, 'execute_script', None)
                                            if drv_exec:
                                                drv_exec("arguments[0].scrollIntoView({block:'center'});", el)
                                                drv_exec("arguments[0].click();", el)
                                                clicked = True
                                        except Exception:
                                            clicked = False
                                except Exception:
                                    clicked = False

                            # wait for product page API to fire
                            post_click_wait = float(getattr(args, 'post_click_wait', 2.0) if args is not None else 2.0)
                            if clicked:
                                time.sleep(post_click_wait)

                            # capture product-page API responses
                            substr = ["/product-page/v1/advert/"]
                            caps = []
                            if capture_fn:
                                try:
                                    caps = capture_fn(drv, substr, timeout=6.0, log_responses=False, wait_for_response=True)
                                except Exception:
                                    caps = []
                            else:
                                try:
                                    caps = _local_capture_at_graphql(drv, substr, timeout=6.0)
                                except Exception:
                                    caps = []

                            # process captures
                            if not caps:
                                return
                            for cap in caps:
                                body = cap.get('decoded') or cap.get('body') or ''
                                if not body:
                                    continue
                                try:
                                    payload = json.loads(body)
                                except Exception:
                                    continue

                                contact = None
                                if extract_contact:
                                    try:
                                        contact = extract_contact(payload)
                                    except Exception:
                                        contact = None
                                else:
                                    def _find_contact(o):
                                        if isinstance(o, dict):
                                            for k, v in o.items():
                                                kl = str(k).lower()
                                                if any(tok in kl for tok in ('phone', 'email', 'contact')):
                                                    return {k: v}
                                                res = _find_contact(v)
                                                if res:
                                                    return res
                                        elif isinstance(o, list):
                                            for it in o:
                                                res = _find_contact(it)
                                                if res:
                                                    return res
                                        return None

                                    try:
                                        contact = _find_contact(payload)
                                    except Exception:
                                        contact = None

                                if not contact:
                                    continue

                                # normalize
                                normalized = None
                                if normalize_contact:
                                    try:
                                        normalized = normalize_contact(contact)
                                    except Exception:
                                        normalized = None
                                if not normalized:
                                    try:
                                        normalized = {k: (v if isinstance(v, str) else str(v)) for k, v in (contact.items() if isinstance(contact, dict) else [])}
                                    except Exception:
                                        normalized = {}

                                normalized.setdefault('advertiserId', str(dealer_id_str))
                                normalized.setdefault('advertiserName', normalized.get('advertiserName') or '')

                                # write CSV
                                try:
                                    if data_path_fn:
                                        csv_path = data_path_fn('dealer_contacts.csv')
                                    else:
                                        csv_path = Path(__file__).resolve().parents[1] / 'data' / 'dealer_contacts.csv'
                                    csv_path.parent.mkdir(parents=True, exist_ok=True)
                                    fields = csv_fields or [
                                        "advertiserId",
                                        "advertiserName",
                                        "advertiserAddressOne",
                                        "advertiserTown",
                                        "advertiserCounty",
                                        "advertiserPostcode",
                                        "email",
                                        "phoneNumberOne",
                                        "website",
                                        "overallReviewRating",
                                        "numberOfReviews",
                                        "source_stock_url",
                                    ]
                                    row = {k: (normalized.get(k) or '') for k in fields}
                                    row['source_stock_url'] = stock_url_in
                                    write_header = not csv_path.exists()
                                    with open(csv_path, 'a', newline='', encoding='utf-8') as cf:
                                        writer = csv.DictWriter(cf, fieldnames=fields)
                                        if write_header:
                                            writer.writeheader()
                                        writer.writerow(row)
                                except Exception:
                                    logger.exception("Failed to write CSV for dealer %s", dealer_id_str)

                                # mark processed
                                try:
                                    try:
                                        from progress import ProgressTracker
                                        pt = ProgressTracker()
                                        pt.mark_dealer_processed(dealer_id_str, row)
                                        pt.close()
                                    except Exception:
                                        ppath = Path(__file__).resolve().parents[1] / 'data' / 'progress.json'
                                        obj = {}
                                        if ppath.exists():
                                            try:
                                                with open(ppath, 'r', encoding='utf-8') as pf:
                                                    obj = json.load(pf) or {}
                                            except Exception:
                                                obj = {}
                                        _ids = obj.get('processed_ids') or obj.get('processedIds') or obj.get('processed') or []
                                        if not isinstance(_ids, list):
                                            _ids = list(_ids)
                                        if str(dealer_id_str) not in set(map(str, _ids)):
                                            _ids.append(str(dealer_id_str))
                                            obj['processed_ids'] = _ids
                                            with open(ppath, 'w', encoding='utf-8') as pf:
                                                json.dump(obj, pf, ensure_ascii=False, indent=2)
                                except Exception:
                                    logger.debug("Failed to persist processed id for %s", dealer_id_str)

                        _enrich_and_persist(driver, dealer_id, stock_url)
                    except Exception:
                        logger.exception("Enrichment failed for %s", dealer_id)

                    visited += 1
                    time.sleep(0.5)
                    continue

                # fallback: if no dealer id, attempt to capture at-graphql responses (existing code path)
                try:
                    substrings = ["/at-graphql", "opname=RetailerDistanceQuery", "RetailerDistanceQuery", "DealerReviewsSummaryQuery", "DealerReviewsQuery", "FeaturedStockQuery"]
                    try:
                        capture_fn = getattr(sys.modules.get('main'), '_capture_matching_responses', None)
                        normalize_postcode = getattr(sys.modules.get('main'), '_normalize_postcode_from_url', None)
                        build_stock = getattr(sys.modules.get('main'), '_build_stock_url', None)
                        if capture_fn is None or normalize_postcode is None or build_stock is None:
                            import main as _main
                            capture_fn = getattr(_main, '_capture_matching_responses', None)
                            normalize_postcode = getattr(_main, '_normalize_postcode_from_url', None)
                            build_stock = getattr(_main, '_build_stock_url', None)
                    except Exception:
                        import main as _main
                        capture_fn = getattr(_main, '_capture_matching_responses', None)
                        normalize_postcode = getattr(_main, '_normalize_postcode_from_url', None)
                        build_stock = getattr(_main, '_build_stock_url', None)

                    if capture_fn is None:
                        caps = _local_capture_at_graphql(driver, substrings, timeout=8.0)
                    else:
                        caps = capture_fn(driver, substrings, timeout=8.0, log_responses=False, wait_for_response=True)

                    if not caps:
                        logger.debug("No matching at-graphql captures for %s", u)
                    else:
                        # extract dealer id from captures (heuristic)
                        dealer_id = None
                        for c in caps:
                            raw = c.get('decoded') or c.get('body') or ''
                            if not raw:
                                continue
                            try:
                                parsed = json.loads(raw)
                            except Exception:
                                parsed = None
                            if parsed is None:
                                continue

                            def _find_dealer_id(obj):
                                if obj is None:
                                    return None
                                if isinstance(obj, dict):
                                    for k, v in obj.items():
                                        kl = str(k).lower()
                                        if kl in ("dealerid", "retailerid", "sellerid", "id"):
                                            if isinstance(v, (str, int)):
                                                return str(v)
                                        if any(tok in kl for tok in ("dealer", "retailer", "seller")):
                                            if isinstance(v, dict):
                                                for kk in ("dealerId", "retailerId", "id", "sellerId"):
                                                    if kk in v and v.get(kk):
                                                        return str(v.get(kk))
                                        res = _find_dealer_id(v)
                                        if res:
                                            return res
                                elif isinstance(obj, list):
                                    for it in obj:
                                        res = _find_dealer_id(it)
                                        if res:
                                            return res
                                return None

                            found = _find_dealer_id(parsed)
                            if found:
                                dealer_id = found
                                break

                        if dealer_id:
                            # early-exit if this dealer is already processed (progress.json)
                            try:
                                ppath = Path(__file__).resolve().parents[1] / 'data' / 'progress.json'
                                processed_set = set()
                                if ppath.exists():
                                    try:
                                        with open(ppath, 'r', encoding='utf-8') as pf:
                                            pobj = json.load(pf) or {}
                                        _ids = pobj.get('processed_ids') or pobj.get('processedIds') or pobj.get('processed') or []
                                        if isinstance(_ids, (list, tuple, set)):
                                            processed_set = set(map(str, _ids))
                                    except Exception:
                                        processed_set = set()
                                if str(dealer_id) in processed_set:
                                    logger.info("Dealer %s already processed (progress.json); skipping", dealer_id)
                                    continue
                            except Exception:
                                pass
                            # build stock url and navigate (reuse logic above)
                            try:
                                import main as _main
                                build_stock = getattr(_main, '_build_stock_url', None)
                                normalize_postcode = getattr(_main, '_normalize_postcode_from_url', None)
                            except Exception:
                                build_stock = None
                                normalize_postcode = None

                            postcode_norm = ''
                            try:
                                if normalize_postcode:
                                    postcode_norm = normalize_postcode(u) or ''
                            except Exception:
                                postcode_norm = ''
                            if not postcode_norm:
                                postcode_norm = 'HP41QU'

                            if build_stock:
                                stock_url = build_stock(postcode_norm.replace(' ', ''), str(dealer_id))
                            else:
                                stock_url = (
                                    "https://www.autotrader.co.uk/cars/retailer/stock?"
                                    + "advertising-location=at_cars&advertising-location=at_profile_cars"
                                    + "&onesearchad=Used&onesearchad=Nearly%20New&onesearchad=New"
                                    + f"&postcode={postcode_norm.replace(' ', '')}&retailerId={dealer_id}&sort=price-asc"
                                )

                            logger.info("Navigating to constructed stock url for dealer %s -> %s", dealer_id, stock_url)
                            try:
                                driver.get(stock_url)
                                time.sleep(1.0)
                            except Exception:
                                logger.exception("Failed to navigate to stock url %s", stock_url)

                            # enrich the stock page (reuse same enrichment helper)
                            try:
                                _enrich_and_persist(driver, dealer_id, stock_url)
                            except Exception:
                                logger.exception("Failed to enrich dealer %s", dealer_id)

                            visited += 1
                            time.sleep(0.5)
                            continue
                except Exception:
                    logger.exception("Failed during capture/stock-url construction for %s", u)
            except KeyboardInterrupt:
                logger.warning("Interrupted by user; stopping navigation")
                break
            except Exception:
                logger.exception("Error while processing url %s: %s", u, sys.exc_info()[1])
                # continue to next url
                continue
        # done
        try:
            driver.quit()
        except Exception:
            pass

        logger.info("Finished processing %d/%d urls", visited, len(urls))
        return 0
    except Exception:
        logger.exception("dealers_cli.run_dealers unexpected failure: %s", sys.exc_info()[1])
        return 1
