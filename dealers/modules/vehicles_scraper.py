"""Vehicle-level scraper that visits post-coded search URLs and captures
the Autotrader at-gateway SearchResults payload via CDP.

Usage:
  - Import and call run_vehicles_scraper() from other modules, or run via
    a small wrapper that passes an argparse `args` object similar to other
    modules in the repo.

Behavior:
  - Reads `data/post_coded_urls.json` (deduped) and visits each URL.
  - For each page it navigates to, it listens to Chrome performance logs and
    uses Network.getResponseBody to capture the response whose URL matches
    the autotrader gateway endpoint:
      https://www.autotrader.co.uk/at-gateway?opname=SearchResultsListingsGridQuery&opname=SearchResultsFacetsWithGroupsQuery
  - When such a payload is observed, the decoded body is printed as a JSON
    line to stdout and optionally appended to an output JSONL file.
"""
from __future__ import annotations

import json
import logging
import time
import sys
from pathlib import Path
from typing import List, Optional

import base64
import gzip
import shutil
import subprocess
import os
import re

logger = logging.getLogger(__name__)


def _env_path(name: str) -> Optional[Path]:
    """Read a filesystem path from environment, returning None when unset."""
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        expanded = os.path.expandvars(os.path.expanduser(raw.strip()))
        return Path(expanded)
    except Exception:
        return None


def _find_node_binary() -> Optional[str]:
    """Best-effort lookup for a Node.js executable."""
    node_cmd = os.environ.get("TRANSFORM_NODE") or os.environ.get("NODE_BIN")
    if node_cmd:
        return node_cmd
    detected = shutil.which("node") or shutil.which("node.exe")
    if detected:
        return detected
    candidates = [
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
        "/usr/local/bin/node",
        "/opt/homebrew/bin/node",
    ]
    for candidate in candidates:
        try:
            if Path(candidate).exists():
                return candidate
        except Exception:
            continue
    return None


def _maybe_export_and_transform(product_output: Path) -> None:
    """Optionally copy payloads and run an external transform script.

    Controlled via environment variables:
    - VEHICLE_EXPORT_JSON_PATH: destination JSON file to receive copied payloads
    - VEHICLE_TRANSFORM_SCRIPT: JavaScript file to execute with Node.js
    - VEHICLE_TRANSFORM_CWD: optional working directory for the script
    """
    export_target = _env_path("VEHICLE_EXPORT_JSON_PATH")
    transform_script = _env_path("VEHICLE_TRANSFORM_SCRIPT")
    transform_cwd = _env_path("VEHICLE_TRANSFORM_CWD")

    if not export_target and not transform_script:
        return

    if export_target:
        try:
            export_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(product_output, export_target)
            logger.info("Copied %s -> %s", product_output, export_target)
        except Exception:
            logger.exception("Failed to copy payloads to %s", export_target)

    if transform_script:
        try:
            if not transform_script.exists():
                logger.warning("VEHICLE_TRANSFORM_SCRIPT does not exist: %s", transform_script)
                return
            node_cmd = _find_node_binary()
            if not node_cmd:
                logger.warning("Node executable not found; install Node.js or set TRANSFORM_NODE/NODE_BIN.")
                return
            run_cwd = transform_cwd or transform_script.parent
            res = subprocess.run(
                [node_cmd, str(transform_script)],
                cwd=str(run_cwd),
                capture_output=True,
                text=True,
                check=False,
            )
            logger.info("Ran transform script: %s (returncode=%s) via %s", transform_script, res.returncode, node_cmd)
            if res.stdout:
                logger.info("transform stdout: %s", res.stdout.strip())
            if res.stderr:
                logger.warning("transform stderr: %s", res.stderr.strip())
        except Exception:
            logger.exception("Failed to run transform script %s", transform_script)


def _default_data_path() -> Path:
    return Path(__file__).parent.parent / "data"


_PAGE_PARAM_RE = re.compile(r"([?&])page=[^&#]*", re.IGNORECASE)


def _normalize_input_url(raw: Optional[str]) -> Optional[str]:
    """Normalize a user-provided URL while preserving its raw query text."""
    if raw is None:
        return None
    try:
        s = str(raw).strip()
    except Exception:
        return None
    if not s:
        return None
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        s = s[1:-1].strip()
    return s or None


def _with_page_param_preserving_url(url: str, page: int) -> str:
    """Set/append `page` without re-parsing or re-encoding the full URL."""
    try:
        p = int(page)
    except Exception:
        p = 1
    if p < 1:
        p = 1

    base, sep_hash, frag = str(url).partition("#")
    if _PAGE_PARAM_RE.search(base):
        updated = _PAGE_PARAM_RE.sub(lambda m: f"{m.group(1)}page={p}", base, count=1)
    else:
        join = "&" if "?" in base else "?"
        updated = f"{base}{join}page={p}"
    if sep_hash:
        return f"{updated}{sep_hash}{frag}"
    return updated


def _read_urls(path: Optional[Path] = None) -> List[str]:
    if path is None:
        path = _default_data_path() / "post_coded_urls.json"
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        logger.exception("Failed to read urls file: %s", path)
        return []
    if not isinstance(data, list):
        logger.error("URL file does not contain a JSON list: %s", path)
        return []
    # dedupe preserving order
    seen = set()
    out = []
    for item in data:
        try:
            key = item if isinstance(item, str) else json.dumps(item, sort_keys=True)
        except Exception:
            key = repr(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _decode_response_body(raw_body: str, base64_flag: bool) -> Optional[str]:
    if not raw_body:
        return None
    try:
        if base64_flag:
            decoded_bytes = base64.b64decode(raw_body)
            try:
                decompressed = gzip.decompress(decoded_bytes)
                return decompressed.decode("utf-8", errors="replace")
            except Exception:
                try:
                    return decoded_bytes.decode("utf-8", errors="replace")
                except Exception:
                    return None
        else:
            return str(raw_body)
    except Exception:
        return None


def _extract_fpa_links_from_parsed(parsed) -> List[str]:
    """Find all `fpaLink` values in a decoded gateway payload.

    Handles payloads that are either a dict or a list. Returns absolute
    URLs (prefixes with the autotrader domain when the link is relative).
    """
    out = []

    def _collect(obj):
        if isinstance(obj, dict):
            # direct shape: {'data': {'searchResults': {'listings': [...]}}}
            if "searchResults" in obj:
                sr = obj.get("searchResults") or {}
                if isinstance(sr, dict):
                    listings = sr.get("listings")
                    if isinstance(listings, list):
                        for li in listings:
                            if isinstance(li, dict):
                                link = li.get("fpaLink")
                                if link:
                                    out.append(link)
            # also check nested dicts
            for v in obj.values():
                _collect(v)
        elif isinstance(obj, list):
            for it in obj:
                _collect(it)

    try:
        _collect(parsed)
    except Exception:
        pass

    # normalize and dedupe while preserving order
    seen = set()
    normed = []
    for l in out:
        try:
            s = str(l).strip()
        except Exception:
            continue
        if not s:
            continue
        if s.startswith("/"):
            s = "https://www.autotrader.co.uk" + s
        if s not in seen:
            seen.add(s)
            normed.append(s)
    return normed


def _append_vehicle_links(links: List[str], path: Optional[Path] = None) -> None:
    """Append unique links to `data/vehicle_links.json` (list of strings).

    If the file exists it merges preserving existing order and appends new
    links found. Creates parent dir if needed.
    """
    if not links:
        return
    if path is None:
        path = _default_data_path() / "vehicle_links.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    existing = []
    try:
        if path.exists():
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
                if isinstance(data, list):
                    # preserve order but dedupe existing
                    seen_tmp = set()
                    for x in data:
                        try:
                            s = str(x).strip()
                        except Exception:
                            continue
                        if not s:
                            continue
                        if s not in seen_tmp:
                            seen_tmp.add(s)
                            existing.append(s)
    except Exception:
        # if file is corrupt, start fresh
        existing = []

    # merge existing and new links, preserving order and ensuring uniqueness
    merged = []
    seen = set()
    for l in existing:
        if l not in seen:
            seen.add(l)
            merged.append(l)
    for l in links:
        try:
            s = str(l).strip()
        except Exception:
            continue
        if not s:
            continue
        if s not in seen:
            seen.add(s)
            merged.append(s)

    try:
        with path.open("w", encoding="utf-8") as fh:
            json.dump(merged, fh, ensure_ascii=False, indent=2)
    except Exception:
        logger.exception("Failed to write vehicle links to %s", path)


def _extract_contact_fields(payload: dict, source_url: str) -> dict:
    """Return a dict with the canonical contact fields (strings) using
    prioritized fallbacks across contactDetails, seller, advertTrackingData.

    Ensures keys for the CSV_FIELDS are present (as empty string when missing).
    """
    # canonical keys expected in CSV_FIELDS
    keys = (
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
    )

    out = {k: "" for k in keys}
    out["source_stock_url"] = source_url or ""

    if not isinstance(payload, dict):
        return out

    cd = payload.get("contactDetails") or {}
    seller = payload.get("seller") or {}
    at = (payload.get("advertTrackingData") or {}).get("advertContext") or {}

    def _coalesce(*vals):
        for v in vals:
            if v is None:
                continue
            if isinstance(v, (int, float)):
                return str(v)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""

    # advertiserId
    out["advertiserId"] = _coalesce(
        at.get("advertiserId"), cd.get("advertiserId"), seller.get("id"), payload.get("advertiserId"), payload.get("advertId")
    )

    # advertiserName
    out["advertiserName"] = _coalesce(cd.get("advertiserName"), seller.get("name"), seller.get("branding", {}).get("description"))

    # address fields
    out["advertiserAddressOne"] = _coalesce(cd.get("advertiserAddressOne"), seller.get("location", {}).get("addressOne"))
    out["advertiserTown"] = _coalesce(cd.get("advertiserTown"), seller.get("location", {}).get("town"), seller.get("location", {}).get("city"))
    out["advertiserCounty"] = _coalesce(cd.get("advertiserCounty"), seller.get("location", {}).get("county"))
    out["advertiserPostcode"] = _coalesce(cd.get("advertiserPostcode"), seller.get("location", {}).get("postcode"))

    # contact methods
    out["email"] = _coalesce(cd.get("email"), seller.get("contact", {}).get("email"), seller.get("branding", {}).get("email"))
    # phoneNumberOne: prefer contactDetails.phoneNumberOne then contact.primaryPhoneNumber then contact.phone
    out["phoneNumberOne"] = _coalesce(
        cd.get("phoneNumberOne"), cd.get("primaryPhoneNumber"), seller.get("contact", {}).get("primaryPhoneNumber"), seller.get("contact", {}).get("phone"), seller.get("contact", {}).get("primaryPhone")
    )

    # website
    out["website"] = _coalesce(cd.get("website"), seller.get("contact", {}).get("website"), seller.get("branding", {}).get("website"))

    # reviews
    out["overallReviewRating"] = _coalesce(cd.get("overallReviewRating"), seller.get("branding", {}).get("overallReviewRating"), seller.get("branding", {}).get("rating"))
    out["numberOfReviews"] = _coalesce(cd.get("numberOfReviews"), seller.get("branding", {}).get("numberOfReviews"))

    return out


def _open_links_in_sequence(driver, links: List[str], pause_between: float = 1.0, block_images: bool = True, block_css: bool = True):
    """Open each link in a new tab/window, wait briefly, then close and return.

    Keeps the original window focused and opens each detail page one at a time.
    Optionally sets CDP Network.setBlockedURLs to block images/CSS for these pages.
    """
    if not links:
        return
    try:
        original = driver.current_window_handle
    except Exception:
        original = None

    # attempt to set blocked resource patterns for the session (safer to call before opening tabs)
    try:
        if block_images or block_css:
            try:
                driver.execute_cdp_cmd("Network.enable", {})
            except Exception:
                pass
            blocked = []
            if block_images:
                blocked.extend(["*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.svg", "*.bmp"])
            if block_css:
                blocked.append("*.css")
            if blocked:
                try:
                    driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": blocked})
                except Exception:
                    logger.debug("Failed to set blocked URLs for detail pages: %s", sys.exc_info()[1])
    except Exception:
        logger.debug("Error while attempting to set blocked URLs for detail pages: %s", sys.exc_info()[1])

    for link in links:
        try:
            # open a blank tab and switch to it
            try:
                driver.execute_script("window.open('about:blank', '_blank');")
            except Exception:
                # fallback: navigate the current window
                driver.get(link)
                time.sleep(pause_between)
                continue

            # switch to new handle (usually last)
            try:
                handles = driver.window_handles
                new_handle = handles[-1]
                driver.switch_to.window(new_handle)
            except Exception:
                # fallback to navigating
                driver.get(link)
                time.sleep(pause_between)
                continue

            # navigate to the detail page
            try:
                driver.get(link)
            except Exception:
                try:
                    # as a last resort, set location via script
                    driver.execute_script("window.location.href = arguments[0];", link)
                except Exception:
                    pass

            # brief pause to let page load / JS fire
            try:
                time.sleep(float(pause_between or 1.0))
            except Exception:
                time.sleep(1.0)

            # Attempt to capture product-page API responses and persist any found contact
            try:
                _process_and_persist_product_page(driver, link)
            except Exception:
                logger.debug("Failed to process/persist product-page contact for %s: %s", link, sys.exc_info()[1])

            # close the tab and switch back
            try:
                driver.close()
            except Exception:
                pass
            try:
                if original and original in driver.window_handles:
                    driver.switch_to.window(original)
                else:
                    # switch to first available
                    if driver.window_handles:
                        driver.switch_to.window(driver.window_handles[0])
            except Exception:
                pass
        except Exception:
            # protect the loop from failing on individual links
            logger.debug("Failed to open detail link %s: %s", link, sys.exc_info()[1])


def _process_and_persist_product_page(driver, page_url: str):
    """Capture /product-page/v1/advert/ responses for the current page, extract contact info,
    normalize and append to data/dealer_contacts.csv, and mark processed ids.

    This re-uses helpers from main.py when available: _extract_contact_from_payload,
    _normalize_contact_for_csv, _data_path, and _persist_mark_dealer.
    """
    # Import helpers (best-effort) from main.py; fall back to local defaults when missing
    try:
        from main import _extract_contact_from_payload, _normalize_contact_for_csv, _data_path, _persist_mark_dealer, CSV_FIELDS
    except Exception:
        _extract_contact_from_payload = None
        _normalize_contact_for_csv = None
        _data_path = lambda name: _default_data_path() / name
        _persist_mark_dealer = None
        CSV_FIELDS = (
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
        )

    # Capture product-page API responses for the current detail page
    captures = []
    try:
        captures = _capture_matching_responses(driver, ["/product-page/v1/advert/"], timeout=6.0, wait_for_response=True)
    except Exception:
        logger.debug("Error while capturing product-page responses for %s: %s", page_url, sys.exc_info()[1])
        captures = []

    if not captures:
        logger.debug("No product-page captures for %s", page_url)
        return

    import csv as _csv
    import os as _os

    csv_path = _data_path("dealer_contacts.csv")
    write_header = not csv_path.exists()

    # Load already-processed ids (best-effort) from progress.json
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
        processed_ids = set()

    # Append any found contacts to CSV
    with open(csv_path, "a", newline="", encoding="utf-8") as cf:
        writer = _csv.DictWriter(cf, fieldnames=CSV_FIELDS)
        if write_header:
            try:
                writer.writeheader()
                try:
                    cf.flush()
                    _os.fsync(cf.fileno())
                except Exception:
                    pass
            except Exception:
                pass

        for c in captures:
            try:
                raw = c.get("decoded") or c.get("body") or ""
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    logger.debug("Failed to parse product-page payload for %s", page_url)
                    continue

                # Try using repository helpers first; then backfill any missing
                # fields with the robust fallback extractor implemented above.
                try:
                    # attempt to obtain a helper-produced contact object
                    try:
                        if _extract_contact_from_payload:
                            contact_obj = _extract_contact_from_payload(payload) or {}
                        else:
                            contact_obj = payload.get("contactDetails") or payload.get("seller") or {}
                    except Exception:
                        contact_obj = payload.get("contactDetails") or payload.get("seller") or {}

                    if _normalize_contact_for_csv:
                        try:
                            normalized = _normalize_contact_for_csv(contact_obj) or {}
                        except Exception:
                            normalized = {}
                    else:
                        normalized = {}

                    # fill any missing canonical fields from our robust extractor
                    try:
                        fallback = _extract_contact_fields(payload, page_url)
                        for fk, fv in fallback.items():
                            if not normalized.get(fk):
                                normalized[fk] = fv
                    except Exception:
                        # if fallback fails, ensure we at least have the minimal mapping
                        normalized = normalized or _extract_contact_fields(payload, page_url)
                except Exception:
                    # final fallback: robust extractor only
                    normalized = _extract_contact_fields(payload, page_url)

                # Build CSV row
                try:
                    normalized.setdefault("advertiserName", normalized.get("advertiserName") or "")
                    row = {k: (normalized.get(k) or "") for k in CSV_FIELDS}
                    row["source_stock_url"] = page_url
                except Exception:
                    row = {k: "" for k in CSV_FIELDS}
                    row["source_stock_url"] = page_url

                did = normalized.get("advertiserId") or ""
                if not did:
                    logger.info("Skipping private seller (no advertiserId) for url=%s", page_url)
                    continue
                # Confirm processed status against durable progress.json on disk to avoid races
                try:
                    ppath_check = _data_path("progress.json")
                    already_processed = False
                    if ppath_check.exists():
                        try:
                            with open(ppath_check, "r", encoding="utf-8") as pf:
                                pobj = json.load(pf) or {}
                            _ids_chk = pobj.get("processed_ids") or pobj.get("processedIds") or pobj.get("processed")
                            if isinstance(_ids_chk, list) and str(did) in set(map(str, _ids_chk)):
                                already_processed = True
                        except Exception:
                            # if reading fails, fall back to in-memory set
                            already_processed = str(did) in processed_ids
                    else:
                        already_processed = str(did) in processed_ids
                    if already_processed:
                        logger.info("Skipping advertiser %s (already in progress file) for url=%s", did, page_url)
                        continue
                except Exception:
                    # conservative fallback: if check fails, skip writing to avoid duplicates
                    try:
                        if str(did) in processed_ids:
                            logger.info("Skipping advertiser %s (already in progress file) for url=%s (fallback)", did, page_url)
                            continue
                    except Exception:
                        pass

                try:
                    writer.writerow(row)
                    try:
                        cf.flush()
                        _os.fsync(cf.fileno())
                    except Exception:
                        pass
                    logger.info("Wrote contact for dealer %s name=%s email=%s phone=%s -> %s", row.get("advertiserId"), row.get("advertiserName"), bool(row.get("email")), bool(row.get("phoneNumberOne")), csv_path)
                except Exception:
                    logger.exception("Failed to write CSV row for %s", page_url)

                # Persist processed id
                try:
                    if _persist_mark_dealer and did:
                        try:
                            _persist_mark_dealer(str(did), row)
                        except Exception:
                            logger.debug("main._persist_mark_dealer failed for %s: %s", did, sys.exc_info()[1])
                    else:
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
                        if str(did) not in set(map(str, _ids)):
                            _ids.append(str(did))
                            data_obj["processed_ids"] = _ids
                            try:
                                with open(ppath, "w", encoding="utf-8") as pf:
                                    json.dump(data_obj, pf, ensure_ascii=False, indent=2)
                            except Exception:
                                logger.debug("Failed to write progress.json for %s: %s", did, sys.exc_info()[1])
                except Exception:
                    logger.debug("Failed to persist processed id for %s: %s", did, sys.exc_info()[1])
            except Exception:
                logger.debug("Failed processing capture for %s: %s", page_url, sys.exc_info()[1])


def _capture_matching_responses(driver, substrings: List[str], timeout: float = 8.0, wait_for_response: bool = False, poll_interval: float = 0.2):
    """Capture response bodies by scanning Chrome performance logs and using CDP.

    Returns a list of dicts: {url, status, requestId, body, decoded}
    """
    found = []
    deadline = time.time() + timeout
    seen_request_ids = set()
    try:
        driver.execute_cdp_cmd("Network.enable", {})
    except Exception:
        pass

    poll = float(poll_interval or 0.2)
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
                            decoded_text = _decode_response_body(raw_body, is_b64)
                        except Exception:
                            raw_body = ""
                            decoded_text = None
                        if wait_for_response:
                            accepted = False
                            if decoded_text:
                                if explicit_match:
                                    accepted = True
                                else:
                                    low = decoded_text.lower()
                                    if "searchresults" in low or "listings" in low:
                                        accepted = True
                            if accepted and request_id not in seen_request_ids:
                                seen_request_ids.add(request_id)
                                found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body, "decoded": decoded_text}
                                found.append(found_item)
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
                            decoded_text = _decode_response_body(raw_body, is_b64)
                        except Exception:
                            raw_body = ""
                            decoded_text = None
                        if wait_for_response:
                            if decoded_text and request_id not in seen_request_ids:
                                seen_request_ids.add(request_id)
                                found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body, "decoded": decoded_text}
                                found.append(found_item)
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


def _install_capture_hook(driver, substrings: List[str]):
    """Install a script to run on every new document that hooks fetch and XHR
    and records responses whose URL contains any of the provided substrings.

    This uses Page.addScriptToEvaluateOnNewDocument so it executes before page
    scripts and is effective for capturing early network responses.
    """
    try:
        # prepare JS with the substrings embedded safely
        import json as _json
        subs = _json.dumps([s.lower() for s in (substrings or [])])
        js = f"""
        (function(){{
            if (window.__ct_captures_installed) return;
            window.__ct_captures_installed = true;
            window.__ct_captures = window.__ct_captures || [];
            const SUBS = {subs};

            function matches(u) {{
                if (!u) return false;
                const low = String(u).toLowerCase();
                return SUBS.some(s => low.indexOf(s) !== -1);
            }}

            const _fetch = window.fetch;
            if (_fetch) {{
                window.fetch = function(input, init) {{
                    return _fetch.apply(this, arguments).then(function(resp) {{
                        try {{
                            const url = (typeof input === 'string') ? input : (input && input.url) || ''; 
                            if (matches(url)) {{
                                try {{
                                    const cloned = resp.clone();
                                    cloned.text().then(function(text) {{
                                        try {{
                                            window.__ct_captures.push({{url: url, body: text}});
                                        }} catch(e){{}}
                                    }}).catch(function(){{}});
                                }} catch(e){{}}
                            }}
                        }} catch(e){{}}
                        return resp;
                    }});
                }};
            }}

            // XHR hook
            try {{
                const open = XMLHttpRequest.prototype.open;
                const send = XMLHttpRequest.prototype.send;
                XMLHttpRequest.prototype.open = function(method, url) {{
                    this.__ct_url = url;
                    return open.apply(this, arguments);
                }};
                XMLHttpRequest.prototype.send = function() {{
                    const that = this;
                    const onreadystatechange = function() {{
                        try {{
                            if (that.readyState === 4) {{
                                try {{
                                    const url = that.__ct_url || that.responseURL || '';
                                    if (matches(url)) {{
                                        try {{
                                            const body = that.responseText || '';
                                            window.__ct_captures.push({{url: url, body: body}});
                                        }} catch(e){{}}
                                    }}
                                }} catch(e){{}}
                            }}
                        }} catch(e){{}}
                    }};
                    this.addEventListener('readystatechange', onreadystatechange);
                    return send.apply(this, arguments);
                }};
            }} catch(e){{}}
        }})();
        """
        try:
            driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": js})
        except Exception:
            # some selenium/driver combos return unexpected errors; ignore
            pass
    except Exception:
        logger.debug("Failed to install capture hook: %s", sys.exc_info()[1])


def _read_window_captures(driver) -> List[dict]:
    """Return and clear any captures collected by the in-page hook (if present)."""
    try:
        caps = driver.execute_script("var c = window.__ct_captures || []; window.__ct_captures = []; return c;")
        if isinstance(caps, list):
            out = []
            for it in caps:
                try:
                    if isinstance(it, dict) and it.get("url"):
                        out.append({"url": it.get("url"), "body": it.get("body")})
                except Exception:
                    continue
            return out
    except Exception:
        pass
    return []


def run_vehicles_scraper(
    headless: bool = False,
    driver_path: Optional[str] = None,
    use_webdriver_manager: bool = True,
    delay_between: float = 1.5,
    max_pages_fallback: int = 10,
    output_jsonl: Optional[Path] = None,
    # Optional single dealer URL to run against (if provided, skip reading post_coded_urls.json)
    single_url: Optional[str] = None,
    # Where to write captured product payloads as a JSON array
    product_output: Optional[Path] = None,
    block_images: bool = True,
    block_css: bool = True,
):
    """Main entry for the vehicle scraper.

    - Reads post-coded URLs, for each URL loads page 1 and tries to capture the
      at-gateway SearchResults payload. If captured, the helper will attempt
      to parse total pages from the payload; otherwise the function will
      paginate up to `max_pages_fallback`.
    - Captured payloads are printed to stdout as JSON lines and optionally
      appended to `output_jsonl`.
    """
    # determine base URLs to process
    if single_url:
        urls = [single_url]
    else:
        urls = _read_urls()
    if not urls:
        logger.warning("No urls to process")
        return 1

    # lazily import selenium and start driver
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except Exception as e:
        logger.exception("selenium is required: %s", e)
        return 2

    options = Options()
    try:
        if headless:
            options.add_argument("--headless=new")
    except Exception:
        if headless:
            options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    # enable performance logs for CDP capture
    try:
        options.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    except Exception:
        pass

    service = None
    try:
        if use_webdriver_manager:
            from webdriver_manager.chrome import ChromeDriverManager
            # detect local Chrome major version so webdriver-manager can fetch a matching driver
            def _get_local_chrome_major() -> Optional[str]:
                try:
                    import winreg
                    for hive, path in (
                        (winreg.HKEY_CURRENT_USER, r"Software\Google\Chrome\BLBeacon"),
                        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Google\Chrome\BLBeacon"),
                    ):
                        try:
                            with winreg.OpenKey(hive, path) as k:
                                v, _ = winreg.QueryValueEx(k, "version")
                                if v:
                                    return str(v).split(".", 1)[0]
                        except Exception:
                            continue
                except Exception:
                    pass
                import subprocess, re
                for p in [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "chrome"]:
                    try:
                        out = subprocess.check_output([p, '--version'], stderr=subprocess.STDOUT, timeout=3)
                        m = re.search(r"(\d+)\.", out.decode())
                        if m:
                            return m.group(1)
                    except Exception:
                        continue
                return None
            major = _get_local_chrome_major()
            if major:
                service = Service(ChromeDriverManager(driver_version=major).install())
            else:
                service = Service(ChromeDriverManager().install())
        else:
            service = Service(driver_path) if driver_path else Service()
    except Exception:
        try:
            service = Service()
        except Exception:
            service = None

    # Try to start Chrome; if startup fails due to chromedriver/Chrome version mismatch,
    # attempt to download a chromedriver matching the local Chrome major version and retry.
    try:
        driver = webdriver.Chrome(service=service, options=options) if service else webdriver.Chrome(options=options)
    except Exception as e:
        logger.exception("Failed to start Chrome WebDriver: %s", time.time())
        # Attempt to handle SessionNotCreated/version mismatch by retrying with a matching driver
        try:
            from selenium.common.exceptions import SessionNotCreatedException
        except Exception:
            SessionNotCreatedException = None
        msg = str(e)
        handled = False
        if (SessionNotCreatedException is not None and isinstance(e, SessionNotCreatedException)) or "This version of ChromeDriver only supports" in msg:
            if use_webdriver_manager:
                try:
                    def _get_local_chrome_major():
                        import subprocess, re
                        paths = [r'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
                                 r'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe', 'chrome']
                        for p in paths:
                            try:
                                out = subprocess.check_output([p, '--version'], stderr=subprocess.STDOUT, shell=False, timeout=5)
                                text = out.decode()
                                m = re.search(r"(\d+)\.\d+\.\d+\.\d+", text)
                                if m:
                                    return m.group(1)
                            except Exception:
                                continue
                        return None
                    # Try to get the Chrome major version from the exception message first (e.g. "Current browser version is 144...")
                    import re
                    major = None
                    m = re.search(r"Current browser version is (\d+)\.", msg)
                    if m:
                        major = m.group(1)
                    else:
                        major = _get_local_chrome_major()
                    if major:
                        logger.warning("ChromeDriver failed to start: %s. Attempting matching driver for major %s", msg, major)
                        # webdriver-manager uses driver_version=... in this older API
                        new_exe = ChromeDriverManager(driver_version=major).install()
                        service = Service(new_exe)
                        driver = webdriver.Chrome(service=service, options=options)
                        handled = True
                except Exception:
                    logger.exception("Failed to download or start matching chromedriver")
        if not handled:
            return 3

    # Optionally block image/CSS resources to reduce bandwidth and speed up navigation
    if block_images or block_css:
        try:
            # ensure Network domain enabled
            try:
                driver.execute_cdp_cmd("Network.enable", {})
            except Exception:
                pass
            blocked = []
            if block_images:
                blocked.extend(["*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.svg", "*.bmp"])
            if block_css:
                blocked.append("*.css")
            if blocked:
                try:
                    driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": blocked})
                    logger.info("Blocking resource patterns via Network.setBlockedURLs: %s", blocked)
                except Exception:
                    logger.debug("Failed to set blocked URLs: %s", sys.exc_info()[1])
        except Exception:
            logger.debug("Error while attempting to block resources: %s", sys.exc_info()[1])

    out_fh = None
    try:
        if output_jsonl:
            output_jsonl.parent.mkdir(parents=True, exist_ok=True)
            out_fh = open(output_jsonl, "a", encoding="utf-8")

        # optional product output path (JSON array)
        if product_output is None:
            product_output = _default_data_path() / "product_payloads.json"

        for idx, base_url in enumerate(urls, start=1):
            try:
                base_url = _normalize_input_url(base_url)
                if not base_url:
                    logger.warning("[%d/%d] Skipping empty URL entry", idx, len(urls))
                    continue
                logger.info("[%d/%d] Loading %s", idx, len(urls), base_url)
                # Preserve single input URLs exactly; add page=1 for list-based runs.
                page1 = base_url if single_url else _with_page_param_preserving_url(base_url, 1)
                try:
                    # aggressively disable cache and install hooks so we catch early responses
                    substrs = ["/at-gateway", "opname=SearchResultsListingsGridQuery", "opname=SearchResultsFacetsWithGroupsQuery"]
                    try:
                        driver.execute_cdp_cmd("Network.enable", {})
                    except Exception:
                        pass
                    try:
                        driver.execute_cdp_cmd("Network.setCacheDisabled", {"cacheDisabled": True})
                    except Exception:
                        pass
                    # drain any existing performance logs so subsequent reads start fresh
                    try:
                        _ = driver.get_log("performance")
                    except Exception:
                        pass
                    # install in-page hooks that capture fetch/XHR responses early
                    try:
                        _install_capture_hook(driver, substrs)
                    except Exception:
                        pass

                    driver.get(page1)
                except Exception:
                    logger.debug("Driver.get failed for %s", page1)

                # capture the gateway response aggressively for the first page
                gateway_caps = []
                caps = _capture_matching_responses(driver, substrs, timeout=8.0, wait_for_response=True)
                # also consult any in-page captures (fetch/XHR hook)
                try:
                    window_caps = _read_window_captures(driver)
                    if window_caps:
                        for wc in window_caps:
                            try:
                                url = wc.get("url") or ""
                                body = wc.get("body") or ""
                                if not url:
                                    continue
                                if not any((u.get("url") or "") == url for u in caps):
                                    caps.append({"url": url, "body": body, "decoded": body})
                            except Exception:
                                continue
                except Exception:
                    pass
                total_pages = None
                if caps:
                    for c in caps:
                        url = c.get("url") or ""
                        low = str(url).lower()
                        if "/at-gateway" in low:
                            body = c.get("decoded") or c.get("body") or ""
                            # store gateway capture in memory
                            gateway_caps.append({"source_url": url, "page_url": page1, "body": body})
                            # log immediate summary only
                            try:
                                body_size = len(body) if body else 0
                                summary = {"source_url": url, "page_url": page1, "body_size": body_size}
                                print(json.dumps(summary, ensure_ascii=False))
                                if out_fh:
                                    rec = {"source_url": url, "page_url": page1, "body": body}
                                    out_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            except Exception:
                                pass
                            # try parse JSON to detect pagination
                            try:
                                parsed = json.loads(body)
                                # log summary including number of links found (parse later)
                                tp = None
                                if isinstance(parsed, dict):
                                    for key in ("total_pages", "totalPages", "totalpages", "total"):
                                        if key in parsed:
                                            tp = int(parsed.get(key) or 0)
                                            break
                                if not tp:
                                    def _find_num(o):
                                        if isinstance(o, dict):
                                            for v in o.values():
                                                r = _find_num(v)
                                                if r:
                                                    return r
                                        elif isinstance(o, list):
                                            for it in o:
                                                r = _find_num(it)
                                                if r:
                                                    return r
                                        elif isinstance(o, (int, float)):
                                            return int(o)
                                        return None
                                    guessed = _find_num(parsed)
                                    if guessed:
                                        try:
                                            total_pages = max(1, (guessed + 11) // 12)
                                        except Exception:
                                            total_pages = None
                                else:
                                    total_pages = tp
                            except Exception:
                                pass

                if not total_pages:
                    total_pages = max_pages_fallback

                # paginate from page 2..total_pages
                for p in range(2, min(total_pages, 200) + 1):
                    page_url = _with_page_param_preserving_url(base_url, p)

                    logger.info("Loading page %d for %s", p, base_url)
                    try:
                        # prepare environment and hooks for the paged navigation too
                        try:
                            driver.execute_cdp_cmd("Network.enable", {})
                        except Exception:
                            pass
                        try:
                            driver.execute_cdp_cmd("Network.setCacheDisabled", {"cacheDisabled": True})
                        except Exception:
                            pass
                        try:
                            _install_capture_hook(driver, substrs)
                        except Exception:
                            pass
                        driver.get(page_url)
                    except Exception:
                        logger.debug("Driver.get failed for paged url %s", page_url)

                    caps = _capture_matching_responses(driver, substrs, timeout=6.0, wait_for_response=True)
                    try:
                        window_caps = _read_window_captures(driver)
                        if window_caps:
                            for wc in window_caps:
                                try:
                                    url = wc.get("url") or ""
                                    body = wc.get("body") or ""
                                    if not url:
                                        continue
                                    if not any((u.get("url") or "") == url for u in caps):
                                        caps.append({"url": url, "body": body, "decoded": body})
                                except Exception:
                                    continue
                    except Exception:
                        pass
                    if caps:
                        for c in caps:
                            url = c.get("url") or ""
                            low = str(url).lower()
                            if "/at-gateway" in low:
                                body = c.get("decoded") or c.get("body") or ""
                                # store in gateway captures
                                gateway_caps.append({"source_url": url, "page_url": page_url, "body": body})
                                try:
                                    body_size = len(body) if body else 0
                                    summary = {"source_url": url, "page_url": page_url, "body_size": body_size}
                                    print(json.dumps(summary, ensure_ascii=False))
                                    if out_fh:
                                        rec = {"source_url": url, "page_url": page_url, "body": body}
                                        out_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                                except Exception:
                                    pass
                                try:
                                    parsed = json.loads(body)
                                    try:
                                        logger.info("Captured gateway payload for %s (bytes=%d)", page_url, len(body or ""))
                                    except Exception:
                                        logger.info("Captured gateway payload for %s", page_url)
                                except Exception:
                                    pass

                    # polite delay between page navigations
                    time.sleep(delay_between)

                # After paginating, we have `gateway_caps` containing at-gateway bodies for this base_url.
                # Extract fpaLinks across all captured gateway payloads and visit each product page to capture product payloads.
                try:
                    fpa_links = []
                    for g in gateway_caps:
                        try:
                            parsed = json.loads(g.get("body") or "")
                        except Exception:
                            parsed = None
                        if parsed:
                            try:
                                links = _extract_fpa_links_from_parsed(parsed)
                                if links:
                                    for L in links:
                                        if L not in fpa_links:
                                            fpa_links.append(L)
                            except Exception:
                                continue

                    # visit each fpa link sequentially and capture product-page payloads
                    product_payloads = []
                    if fpa_links:
                        # helper to visit and capture
                        def _visit_and_capture(links_list):
                            out = []
                            for link in links_list:
                                try:
                                    # open in current window
                                    driver.get(link)
                                except Exception:
                                    try:
                                        driver.execute_script("window.location.href = arguments[0];", link)
                                    except Exception:
                                        continue
                                # small pause for scripts to fire
                                try:
                                    time.sleep(1.0)
                                except Exception:
                                    pass
                                try:
                                    prods = _capture_matching_responses(driver, ["/product-page/v1/advert/"], timeout=6.0, wait_for_response=True)
                                except Exception:
                                    prods = []
                                if prods:
                                    for p in prods:
                                        try:
                                            raw = p.get("decoded") or p.get("body") or ""
                                            if not raw:
                                                continue
                                            try:
                                                obj = json.loads(raw)
                                            except Exception:
                                                obj = raw
                                            out.append({"source_page": link, "payload": obj})
                                        except Exception:
                                            continue
                            return out

                        try:
                            product_payloads = _visit_and_capture(fpa_links)
                        except Exception:
                            product_payloads = []

                    # persist product payloads to JSON array file
                    try:
                        if product_payloads:
                            product_output.parent.mkdir(parents=True, exist_ok=True)
                            # load existing if present and merge unique by payload/ad id
                            existing = []
                            try:
                                if product_output.exists():
                                    with product_output.open("r", encoding="utf-8") as pf:
                                        existing = json.load(pf) or []
                            except Exception:
                                existing = []
                            merged = existing[:]
                            seen_keys = set()
                            for ex in merged:
                                try:
                                    key = json.dumps(ex.get("payload") if isinstance(ex, dict) else ex, sort_keys=True)
                                except Exception:
                                    key = repr(ex)
                                seen_keys.add(key)
                            for it in product_payloads:
                                try:
                                    key = json.dumps(it.get("payload") if isinstance(it, dict) else it, sort_keys=True)
                                except Exception:
                                    key = repr(it)
                                if key not in seen_keys:
                                    seen_keys.add(key)
                                    merged.append(it)
                            with product_output.open("w", encoding="utf-8") as pf:
                                json.dump(merged, pf, ensure_ascii=False, indent=2)
                            logger.info("Wrote %d product payloads to %s", len(product_payloads), product_output)

                            _maybe_export_and_transform(product_output)
                    except Exception:
                        logger.exception("Failed to write product payloads to %s", product_output)
                except Exception:
                    logger.debug("Failed to extract and capture fpa links for %s", base_url)

            except Exception:
                logger.exception("Failed processing base url %s", base_url)

    finally:
        try:
            if out_fh:
                out_fh.close()
        except Exception:
            pass
        try:
            driver.quit()
        except Exception:
            pass

    return 0


def run_from_args(args) -> int:
    """Adapter to be called from main's CLI (similar pattern to other modules)."""
    out = getattr(args, "output", None)
    output_path = Path(out) if out else None
    single = _normalize_input_url(getattr(args, "vehicle_url", None) or os.environ.get("VEHICLE_SCRAPER_URL"))
    # Prompt only in interactive terminals when a URL was not provided.
    if not single:
        try:
            if sys.stdin and sys.stdin.isatty():
                prompt = "Enter dealer first page URL (leave blank to use data/post_coded_urls.json): "
                single = _normalize_input_url(input(prompt))
        except Exception:
            single = None
    single = single or None

    prod_out_raw = os.environ.get("VEHICLE_PRODUCT_OUTPUT")
    prod_out = Path(prod_out_raw) if prod_out_raw else (_default_data_path() / "product_payloads.json")
    return run_vehicles_scraper(
        headless=getattr(args, "headless", False),
        driver_path=getattr(args, "driver_path", None),
        use_webdriver_manager=True,
        delay_between=getattr(args, "delay", 1.5),
        output_jsonl=output_path,
        single_url=single,
        product_output=prod_out,
    )
