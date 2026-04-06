"""Vehicle-level capture runner.

This module is invoked by `main.py --vehicles` and will:
- load `data/vehicle_links.json` (list of product-page URLs)
- open each URL in Chrome, intercept `/product-page/v1/advert/` responses
- extract contact information (use `advertiserId` as dealer id)
- normalize and append CSV rows to `data/dealer_contacts.csv`
- mark processed ids in progress.json using main._persist_mark_dealer

This implementation re-uses helper functions defined in `main.py`.
"""
from __future__ import annotations

import json
import logging
import time
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _safe_get_advertiser_id_from_payload(payload: Any) -> Optional[str]:
    try:
        # common locations
        if isinstance(payload, dict):
            # contactDetails.advertiserId
            cd = payload.get("contactDetails") or {}
            if isinstance(cd, dict) and cd.get("advertiserId"):
                return str(cd.get("advertiserId"))
            # seller.id
            seller = payload.get("seller") or {}
            if isinstance(seller, dict) and seller.get("id"):
                return str(seller.get("id"))
            # advertTrackingData.advertContext.advertiserId
            at = payload.get("advertTrackingData") or {}
            if isinstance(at, dict):
                adv = at.get("advertContext") or {}
                if isinstance(adv, dict) and adv.get("advertiserId"):
                    return str(adv.get("advertiserId"))
            # top-level advertiserId
            if payload.get("advertiserId"):
                return str(payload.get("advertiserId"))
    except Exception:
        return None
    return None


def run_vehicles(args) -> int:
    """Entry point for --vehicles CLI flag.

    args: argparse.Namespace passed from main.py. Expected attributes used:
      - headless
      - driver_path (optional)
      - use_webdriver_manager (optional)
      - user_agent (optional)
      - log_responses (optional)
    """
    try:
        # import helpers from main to reuse existing logic
        from main import (
            connect_chrome_driver,
            _capture_matching_responses,
            _normalize_contact_for_csv,
            _data_path,
            _extract_contact_from_payload,
        )
    except Exception as e:
        logger.exception("Failed to import helpers from main.py: %s", e)
        return 1

    # load vehicle links
    links_path = _data_path("vehicle_links.json")
    if not links_path.exists():
        logger.error("vehicle links file not found: %s", links_path)
        return 1
    try:
        with links_path.open("r", encoding="utf-8") as fh:
            links = json.load(fh) or []
    except Exception as e:
        logger.exception("Failed to read vehicle links: %s", e)
        return 1

    if not isinstance(links, list) or not links:
        logger.error("No vehicle links to process in %s", links_path)
        return 1

    driver = None
    try:
        driver = connect_chrome_driver(
            headless=bool(getattr(args, "headless", False)),
            driver_path=getattr(args, "driver_path", None),
            use_webdriver_manager=getattr(args, "use_webdriver_manager", True),
            enable_performance_logging=True,
            user_agent=getattr(args, "user_agent", None),
        )

        csv_path = _data_path("dealer_contacts.csv")
        write_header = not csv_path.exists()

        # Load processed ids into an in-memory set for fast checks and to update at end
        processed_ids = set()
        try:
            ppath = _data_path("progress.json")
            if ppath.exists():
                with open(ppath, "r", encoding="utf-8") as pf:
                    obj = json.load(pf) or {}
                _ids = obj.get("processed_ids") or obj.get("processedIds") or obj.get("processed")
                if isinstance(_ids, list):
                    processed_ids = set(map(str, _ids))
        except Exception:
            logger.debug("Failed to read progress.json at startup: %s", sys.exc_info()[1])

        def _is_processed_local(advertiser_id: str) -> bool:
            return str(advertiser_id) in processed_ids

        def _mark_processed_local(advertiser_id: str, row: Dict[str, Any]):
            """Add advertiser_id to progress.json processed_ids and update local cache."""
            aid = str(advertiser_id)
            if aid in processed_ids:
                return
            try:
                ppath = _data_path("progress.json")
                data_obj = {}
                if ppath.exists():
                    try:
                        with open(ppath, "r", encoding="utf-8") as pf:
                            data_obj = json.load(pf) or {}
                    except Exception:
                        data_obj = {}
                _ids = data_obj.get("processed_ids") or data_obj.get("processedIds") or data_obj.get("processed")
                if not isinstance(_ids, list):
                    _ids = []
                if aid not in set(map(str, _ids)):
                    _ids.append(aid)
                    data_obj["processed_ids"] = _ids
                    with open(ppath, "w", encoding="utf-8") as pf:
                        json.dump(data_obj, pf, ensure_ascii=False, indent=2)
                processed_ids.add(aid)
                logger.info("Marked advertiser %s processed; progress file=%s", aid, ppath)
            except Exception:
                logger.debug("Failed to persist processed id %s: %s", aid, sys.exc_info()[1])

        # open CSV file once for append and ensure writes are flushed to disk immediately
        import csv as _csv
        import os as _os

        with open(csv_path, "a", newline="", encoding="utf-8") as cf:
            writer = _csv.DictWriter(cf, fieldnames=(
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
            ))
            if write_header:
                try:
                    writer.writeheader()
                    try:
                        cf.flush()
                        _os.fsync(cf.fileno())
                    except Exception:
                        # best-effort flush; ignore failures
                        pass
                except Exception:
                    pass

            for idx, url in enumerate(links, start=1):
                try:
                    logger.info("[%d/%d] Loading vehicle page: %s", idx, len(links), url)
                    try:
                        driver.get(url)
                    except Exception:
                        logger.debug("driver.get() failed for %s: %s", url, sys.exc_info()[1])
                        # still attempt to capture network events

                    # wait briefly for network activity
                    time.sleep(0.25)

                    captures = _capture_matching_responses(
                        driver,
                        ["/product-page/v1/advert/"],
                        timeout=6.0,
                        log_responses=bool(getattr(args, "log_responses", False)),
                        wait_for_response=True,
                    )

                    if not captures:
                        logger.warning("No product-page captures for %s", url)
                        continue

                    for c in captures:
                        raw = c.get("decoded") or c.get("body") or ""
                        if not raw:
                            continue
                        try:
                            payload = json.loads(raw)
                        except Exception:
                            logger.debug("Failed to parse capture body for %s", url)
                            continue

                        # Extract advertiser id from common locations
                        adv_id = _safe_get_advertiser_id_from_payload(payload)
                        # If normaliser can find contact container, use it
                        contact = _extract_contact_from_payload(payload) or {}

                        # If contact is empty but payload contains contactDetails/seller, use them
                        if not contact and isinstance(payload, dict):
                            if payload.get("contactDetails"):
                                contact = payload.get("contactDetails")
                            elif payload.get("seller"):
                                contact = payload.get("seller")

                        # ensure advertiserId present in contact dict for normalization
                        if adv_id:
                            try:
                                if isinstance(contact, dict):
                                    contact.setdefault("advertiserId", adv_id)
                                else:
                                    contact = {"advertiserId": adv_id}
                            except Exception:
                                pass

                        normalized = _normalize_contact_for_csv(contact)

                        # fallback: set advertiserId if missing in normalized
                        if not normalized.get("advertiserId") and adv_id:
                            normalized["advertiserId"] = str(adv_id)

                        # ensure source_stock_url points to the vehicle page
                        normalized.setdefault("advertiserName", normalized.get("advertiserName") or "")
                        row = {k: (normalized.get(k) or "") for k in (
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
                        )}
                        row["source_stock_url"] = url

                        # If advertiserId present and already processed, skip writing/persisting
                        did_check = normalized.get("advertiserId") or adv_id
                        # If no advertiser id present, this is likely a private seller — skip
                        if not did_check:
                            logger.info("Skipping private seller (no advertiserId) for url=%s", url)
                            continue
                        try:
                            if did_check and _is_processed_local(did_check):
                                logger.info("Skipping advertiser %s (already in progress file) for url=%s", did_check, url)
                                continue
                        except Exception:
                            # if check fails, proceed to attempt writing
                            logger.debug("Failed running processed-id check for %s: %s", did_check, sys.exc_info()[1])

                        try:
                            writer.writerow(row)
                            try:
                                cf.flush()
                                _os.fsync(cf.fileno())
                            except Exception:
                                # best-effort flush; ignore failures
                                pass
                            logger.info(
                                "Wrote contact for dealer %s name=%s email=%s phone=%s -> %s",
                                row.get("advertiserId"),
                                row.get("advertiserName"),
                                bool(row.get("email")),
                                bool(row.get("phoneNumberOne")),
                                csv_path,
                            )
                        except Exception:
                            logger.exception("Failed to write CSV row for %s", url)

                        # persist processed id (fallback: write to data/progress.json)
                        try:
                            did_for_progress = str(row.get("advertiserId") or "")
                            if did_for_progress:
                                try:
                                    # attempt to call main._persist_mark_dealer if available
                                    from main import _persist_mark_dealer as _main_persist
                                    _main_persist(did_for_progress, row)
                                    logger.info("Persisted processed id via main._persist_mark_dealer: %s", did_for_progress)
                                    # ensure local cache is updated
                                    try:
                                        _mark_processed_local(did_for_progress, row)
                                    except Exception:
                                        logger.debug("Failed to update local cache after main persist for %s: %s", did_for_progress, sys.exc_info()[1])
                                except Exception:
                                    # fallback local implementation: write to data/progress.json
                                    _mark_processed_local(did_for_progress, row)
                        except Exception:
                            logger.debug("Failed to persist processed id (outer) for %s: %s", url, sys.exc_info()[1])

                except Exception:
                    logger.exception("Failed processing vehicle url: %s", url)

    except Exception:
        logger.exception("vehicles_runner encountered an error: %s", sys.exc_info()[1])
        return 2
    finally:
        try:
            if driver:
                driver.quit()
        except Exception:
            pass

    logger.info("Finished processing %d vehicle links", len(links))
    return 0
