from typing import Any, Dict, Optional
import math
import logging
from pathlib import Path
import json
import sys

logger = logging.getLogger(__name__)


def _build_stock_url(postcode_norm: str, dealer_id: str) -> str:
    return (
        "https://www.autotrader.co.uk/cars/retailer/stock?"
        + "advertising-location=at_cars&advertising-location=at_profile_cars"
        + "&onesearchad=Used&onesearchad=Nearly%20New&onesearchad=New"
        + f"&postcode={postcode_norm}&retailerId={dealer_id}&sort=price-asc"
    )


def _find_cursor_in_obj(obj: Any) -> Optional[Dict[str, Any]]:
    cursor_keys = ("nextCursor", "cursor", "endCursor", "after", "afterCursor", "pageCursor", "next", "next_page", "page")
    try:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in cursor_keys and v:
                    return {k: v}
                found = _find_cursor_in_obj(v)
                if found:
                    return found
        elif isinstance(obj, list):
            for item in obj:
                found = _find_cursor_in_obj(item)
                if found:
                    return found
    except Exception:
        return None
    return None


def _process_payload_and_emit(payload: Any, page_url: str, postcode_norm: str) -> Dict[str, Any]:
    """Parse payload (dict or list), emit per-dealer stock_url JSON lines, and return metadata."""
    total_pages = 1
    cursor_info = None
    emitted_count = 0
    found_dealers = []
    try:
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if not isinstance(item, dict):
                continue
            dealer_list = item.get("data", {}).get("search", {}).get("dealers")
            if dealer_list is None:
                dealer_list = item.get("data", {}).get("search", {}).get("dealers", {})
            if dealer_list is None:
                continue

            dealers = []
            size = None
            total = 0
            if isinstance(dealer_list, dict):
                if "dealerList" in dealer_list:
                    dl = dealer_list.get("dealerList") or {}
                    if isinstance(dl, dict):
                        size = dl.get("size")
                        total = dl.get("totalElements") or dl.get("total") or 0
                        dealers = dl.get("dealers") or []
                    elif isinstance(dl, list):
                        dealers = dl
                elif "dealers" in dealer_list and isinstance(dealer_list.get("dealers"), list):
                    dealers = dealer_list.get("dealers")
                    size = dealer_list.get("size")
                    total = dealer_list.get("totalElements") or dealer_list.get("total") or 0
                else:
                    for v in dealer_list.values():
                        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                            dealers = v
                            break
            elif isinstance(dealer_list, list):
                dealers = dealer_list

            try:
                if size in (None, ""):
                    size = len(dealers)
                else:
                    size = int(size)
            except Exception:
                size = len(dealers)
            try:
                total = int(total)
            except Exception:
                total = 0

            if size and total:
                total_pages = max(total_pages, math.ceil(total / size))

            if not cursor_info:
                cursor_info = _find_cursor_in_obj(item)

            logger.debug("Found %d dealers in payload for %s", len(dealers), page_url)
            for d in dealers:
                try:
                    dealer_id = d.get("dealerId") or d.get("dealer_id") or d.get("id")
                    dealer_name = d.get("name")
                    if not dealer_id:
                        continue
                    stock_url = _build_stock_url(postcode_norm, dealer_id)
                    rec = {"dealerId": dealer_id, "name": dealer_name, "stock_url": stock_url}
                    found_dealers.append(rec)
                    emitted_count += 1
                except Exception:
                    logger.debug("Failed to build dealer record for %s: %s", page_url, sys.exc_info()[1])
            # Additionally, attempt to extract product permalinks (fpaLink) from any
            # listing arrays present in the payload. This is heuristic: many
            # Autotrader search payloads include a "listings" array where each
            # element may contain an "fpaLink" field pointing to the product page.
            fpa_links = []

            # First, explicitly check for common 'listings' keys (case-insensitive)
            # and pull fpaLink variants directly from each listing element. This
            # handles the common shape: { ... "listings": [ { "fpaLink": "/..." }, ... ] }
            def _collect_from_listings(obj: Any):
                try:
                    if isinstance(obj, dict):
                        for k, v in obj.items():
                            if isinstance(k, str) and k.lower() == "listings" and isinstance(v, list):
                                for it in v:
                                    if not isinstance(it, dict):
                                        continue
                                    for key in ("fpaLink", "fpa_link", "fpaUrl", "fpaURL"):
                                        if key in it and it.get(key):
                                            try:
                                                fpa_links.append(str(it.get(key)))
                                            except Exception:
                                                pass
                            else:
                                _collect_from_listings(v)
                    elif isinstance(obj, list):
                        for it in obj:
                            _collect_from_listings(it)
                except Exception:
                    return

            _collect_from_listings(item)

            # Fallback/extra: recursive collector that looks for lists of dicts
            # anywhere and attempts to find known fpa keys inside elements.
            def _collect_fpa_links(obj: Any):
                try:
                    if isinstance(obj, dict):
                        for k, v in obj.items():
                            if isinstance(v, list):
                                # If list contains dicts with fpaLink, collect them
                                if v and all(isinstance(x, dict) for x in v):
                                    for it in v:
                                        if not isinstance(it, dict):
                                            continue
                                        for key in ("fpaLink", "fpa_link", "fpaUrl", "fpaURL"):
                                            if key in it and it.get(key):
                                                try:
                                                    fpa_links.append(str(it.get(key)))
                                                except Exception:
                                                    pass
                            # recurse
                            _collect_fpa_links(v)
                    elif isinstance(obj, list):
                        for it in obj:
                            _collect_fpa_links(it)
                except Exception:
                    return

            _collect_fpa_links(item)
    except Exception:
        logger.debug("_process_payload_and_emit general failure for %s: %s", page_url, sys.exc_info()[1])
    logger.info("Emitted %d dealers for payload at %s", emitted_count, page_url)
    return {
        "total_pages": int(total_pages),
        "cursor": cursor_info,
        "emitted": emitted_count,
        "dealers": found_dealers,
        "fpa_links": list(dict.fromkeys(fpa_links)) if "fpa_links" in locals() else [],
    }
