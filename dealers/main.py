#!/usr/bin/env python3
"""Selenium helper + URL constructor for dealer scraping.

- construct_dealer_urls(): reads uk_postcodes_1mi_nonoverlap.json and writes dealer_urls.json
- connect_chrome_driver(): lazy-loads selenium and webdriver-manager and starts Chrome
- _capture_matching_responses(): uses performance logs + CDP to fetch response bodies
- _open_urls_in_browser(): navigates to each URL and optionally captures matching responses
- CLI: `python main.py --construct` builds urls; running without --construct opens URLs from dealer_urls.json
"""
from __future__ import annotations

import logging
import os
import time
import threading
import signal
from datetime import datetime
import random
import urllib.robotparser
import urllib.request
from pathlib import Path
from typing import Dict, Optional, Any, List
import json
import csv
import base64
import gzip
import math
import re
import argparse
import sys

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# Canonical CSV fields and order
CSV_FIELDS = [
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

# Import modularized helpers grouped under `modules` package (safe fallbacks retained)
try:
	from modules import urls as _urls_mod
except Exception:
	_urls_mod = None

try:
	from modules import processing as _proc_mod
except Exception:
	_proc_mod = None

try:
	from modules import browser as _browser_mod
except Exception:
	_browser_mod = None


# Prefer a `data/` directory for persistent JSON/CSV files when present; fall back
# to file at project root to preserve backwards compatibility.
DATA_DIR = Path(__file__).parent / "data"


def _data_path(name: str) -> Path:
	"""Return a path inside the repository `data/` directory for the given name.

	Ensure the `data/` directory exists and prefer it for all durable outputs
	(JSON, CSV, progress DB). Only if the `data/` directory cannot be created
	do we fall back to placing the file next to `main.py` for backwards
	compatibility.
	"""
	try:
		DATA_DIR.mkdir(parents=True, exist_ok=True)
		return DATA_DIR / name
	except Exception:
		# fallback to previous location next to main.py
		return Path(__file__).parent / name



def _read_env_dealers_url(env_path: Optional[Path] = None) -> Optional[str]:
	"""Read DEALERS_URL from a .env file next to this module, if present."""
	env_path = env_path or (Path(__file__).parent / ".env")
	# delegate to modularized implementation when available
	if _urls_mod is not None and hasattr(_urls_mod, "_read_env_dealers_url"):
		try:
			return _urls_mod._read_env_dealers_url(env_path)
		except Exception:
			pass
	# fallback inline implementation
	if not env_path.exists():
		return None
	try:
		for line in env_path.read_text(encoding="utf-8").splitlines():
			line = line.strip()
			if not line or line.startswith("#"):
				continue
			if line.startswith("DEALERS_URL="):
				_, val = line.split("=", 1)
				return val.strip()
	except Exception:
		return None
	return None


def construct_dealer_urls(
	input_json: Optional[str] = None,
	output_json: Optional[str] = None,
	template_url: Optional[str] = None,
):
	"""Read postcode JSON, construct dealer URLs and write them to output JSON.

	input_json: path to JSON list of postcode objects (default: uk_postcodes_1mi_nonoverlap.json)
	output_json: where to write the array of URLs (default: dealer_urls.json)
	template_url: URL template that contains a literal '*' where postcode should go; if omitted read from .env or fallback.
	"""
	# delegate to urls module when available
	if _urls_mod is not None and hasattr(_urls_mod, "construct_dealer_urls"):
		return _urls_mod.construct_dealer_urls(input_json=input_json, output_json=output_json, template_url=template_url)
	# otherwise run original inline implementation (kept for fallback)
	input_path = Path(input_json) if input_json else _data_path("uk_postcodes_1mi_nonoverlap.json")
	output_path = Path(output_json) if output_json else _data_path("dealer_urls.json")

	if template_url is None:
		template_url = _read_env_dealers_url(None)
	if not template_url:
		# fallback
		template_url = (
			"https://www.autotrader.co.uk/cars/dealers/search?advertising-location=at_cars"
			"&forSale=on&metropolitan=maidenhead&postcode=*&radius=5&sort=distance&toOrder=on"
		)

	logger.info("Reading postcodes from: %s", input_path)
	with input_path.open("r", encoding="utf-8") as fh:
		data = json.load(fh)

	urls: List[str] = []
	for item in data:
		if not isinstance(item, dict):
			continue
		code = item.get("postcode") or item.get("code")
		if not code:
			continue
		code = str(code).strip().replace(" ", "+")
		urls.append(template_url.replace("*", code))

	with output_path.open("w", encoding="utf-8") as fh:
		json.dump(urls, fh, ensure_ascii=False, indent=2)

	logger.info("Wrote %d urls to %s", len(urls), output_path)
	return output_path


def _find_chromedriver_in_repo_root() -> Optional[str]:
	"""Return path to chromedriver in repo root (parent of this directory) if present."""
	here = Path(__file__).resolve()
	repo_root = here.parents[1]
	for name in ("chromedriver", "chromedriver.exe"):
		candidate = repo_root / name
		if candidate.exists() and os.access(candidate, os.X_OK):
			return str(candidate)
	return None


def connect_chrome_driver(
	headless: bool = False,
	driver_path: Optional[str] = None,
	use_webdriver_manager: bool = True,
	implicit_wait: int = 10,
	experimental_options: Optional[Dict] = None,
	enable_performance_logging: bool = False,
	user_agent: Optional[str] = None,
) -> Any:
	"""Create and return a Chrome WebDriver. Imports selenium lazily.

	Raises RuntimeError with a helpful message if selenium is not installed.
	"""
	try:
		from selenium import webdriver
		from selenium.webdriver.chrome.options import Options
		from selenium.webdriver.chrome.service import Service
	except Exception as e:
		raise RuntimeError("selenium is required to use connect_chrome_driver; install with: pip install selenium") from e

	# webdriver-manager optional
	try:
		from webdriver_manager.chrome import ChromeDriverManager
	except Exception:
		ChromeDriverManager = None

	options = Options()
	if headless:
		options.add_argument("--headless=new")
	options.add_argument("--disable-gpu")
	options.add_argument("--no-sandbox")
	options.add_argument("--disable-dev-shm-usage")
	options.add_argument("--window-size=1920,1080")

	if experimental_options:
		for k, v in experimental_options.items():
			options.add_experimental_option(k, v)

	# set a custom User-Agent if provided (opt-in)
	if user_agent:
		# Use the --user-agent switch to set it
		options.add_argument(f"--user-agent={user_agent}")

	if enable_performance_logging:
		# Request Chrome to emit performance logs (Network events) available via driver.get_log('performance')
		# Request Chrome to emit performance logs (Network events) available via driver.get_log('performance')
		# Use the goog:loggingPrefs capability; avoid setting 'w3c' capability here since some
		# chromedriver versions reject unknown capabilities and raise InvalidArgumentException.
		options.set_capability("goog:loggingPrefs", {"performance": "ALL"})

	executable_path = None
	if driver_path:
		executable_path = driver_path
	else:
		repo_driver = _find_chromedriver_in_repo_root()
		if repo_driver:
			executable_path = repo_driver
		elif use_webdriver_manager:
			if ChromeDriverManager is None:
				raise RuntimeError("webdriver-manager not available; install it or provide driver_path")
			# Detect local Chrome major version and request a matching driver when possible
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
							# ignore registry lookup errors for this hive and continue
							continue
				except Exception:
					# Registry lookup failed (not Windows or permission); fall back to exe probe
					pass
				# fallback: try calling chrome --version on common paths
				import subprocess, re
				for p in [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "chrome"]:
					try:
						out = subprocess.check_output([p, '--version'], stderr=subprocess.STDOUT, timeout=3)
						m = re.search(r"(\d+)\.", out.decode())
						if m:
							return m.group(1)
					except Exception:
						# ignore path check failures and try next path
						continue
				return None
			major = _get_local_chrome_major()
			if major:
				executable_path = ChromeDriverManager(driver_version=major).install()
			else:
				executable_path = ChromeDriverManager().install()
		else:
			raise RuntimeError("No driver_path provided and webdriver_manager disabled.")

	# Start Chrome; if the driver fails to start due to a version mismatch, try to
	# detect the local Chrome major version and download a matching chromedriver
	service = Service(executable_path=executable_path)
	logger.info("🚀 Starting Chrome... (driver=%s)", executable_path)
	try:
		driver = webdriver.Chrome(service=service, options=options)
	except Exception as e:
		# SessionNotCreatedException is raised when chromedriver and Chrome versions mismatch
		from selenium.common.exceptions import SessionNotCreatedException
		msg = str(e)
		handled = False
		if (isinstance(e, SessionNotCreatedException) or "This version of ChromeDriver only supports" in msg) and use_webdriver_manager and ChromeDriverManager is not None:
			logger.warning("ChromeDriver failed to start: %s. Attempting to download a matching driver...", msg)
			# Attempt to discover local Chrome major version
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
			major = _get_local_chrome_major()
			if major:
				try:
					# webdriver-manager expects driver_version=... for this API
					new_exe = ChromeDriverManager(driver_version=major).install()
					service = Service(executable_path=new_exe)
					logger.info("Retrying with chromedriver for Chrome major %s (driver=%s)", major, new_exe)
					driver = webdriver.Chrome(service=service, options=options)
					handled = True
				except Exception as e2:
					logger.exception("Failed to download or start matching chromedriver: %s", e2)
		if not handled:
			raise

	driver.implicitly_wait(implicit_wait)
	# publish driver to module-level var so signal handler can attempt to quit it
	try:
		global _CURRENT_DRIVER
		_CURRENT_DRIVER = driver
	except Exception:
		logger.debug("Failed to set module-level driver reference: %s", sys.exc_info()[1])
	return driver


def _capture_matching_responses(driver, substrings: List[str], timeout: float = 8.0, log_responses: bool = False, wait_for_response: bool = False, poll_interval: float = 0.5):
	"""Scan Chrome performance logs and CDP to capture response bodies whose URL contains any of substrings.

	Returns a list of dicts: {url, status, requestId, body}

	wait_for_response: if True, poll more aggressively and keep waiting until a matching
	response is observed or the timeout expires. This is useful for post-coded URL loads
	where we want to block until the server returns the RetailerSearch payload.
	poll_interval: base polling interval in seconds (overridden to a small value when
	wait_for_response=True).
	"""
	found = []
	deadline = time.time() + timeout
	seen_request_ids = set()

	# ensure Network domain enabled (harmless if already)
	try:
		driver.execute_cdp_cmd("Network.enable", {})
	except Exception:
		pass

	# choose polling interval: be more responsive when waiting for a specific response
	poll = float(poll_interval or 0.5)
	if wait_for_response:
		poll = min(poll, 0.1)

	while time.time() < deadline:
		try:
			logs = driver.get_log("performance")
		except Exception:
			logs = []

		# Debug: write raw performance log chunk to captures for offline inspection
		# NOTE: previously raw performance logs were written to disk here for offline
		# inspection. That behavior was removed to avoid creating files. Keep logs
		# available via in-memory `logs` variable and debug logging only.

		# We'll track pending requests (requestId -> meta) so that if a response
		# is announced by Network.responseReceived but its body isn't yet
		# available, we can retry fetching it later when Network.loadingFinished
		# is observed. This improves reliability for post-coded at-graphql
		# responses that may arrive slightly after initial events.
		pending: Dict[str, Dict[str, Any]] = {}
		for entry in logs:
			try:
				msg = json.loads(entry.get("message", "{}"))
				payload = msg.get("message") or {}
				method = payload.get("method")
				params = payload.get("params") or {}
				# Response received: record and attempt to fetch body immediately
				if method == "Network.responseReceived":
					response = params.get("response") or {}
					url = response.get("url", "")
					request_id = params.get("requestId")
					status = response.get("status")
					# determine if this is an explicit match based on caller-provided substrings
					explicit_match = False
					try:
						explicit_match = bool(substrings and any(s in url for s in substrings))
					except Exception:
						explicit_match = False
					# fallback heuristic when wait_for_response: only capture the
					# specific Autotrader at-gateway SearchResults payload. This
					# avoids matching other gateway endpoints like at-secure-gateway.
					fallback_candidate = False
					if wait_for_response:
						mt = str(response.get("mimeType") or "").lower()
						u_l = str(url or "")
						try:
							low = u_l.lower()
							# Require path contains /at-gateway and both opname values
							# present in the query string. This is a strict filter
							# matching the desired endpoint only.
							if "/at-gateway" in low and \
							   "opname=searchresultslistingsgridquery" in low and \
							   "opname=searchresultsfacetswithgroupsquery" in low:
								fallback_candidate = True
						except Exception:
							fallback_candidate = False
					# if either explicit match or fallback candidate, initialize pending and try to read body
					if explicit_match or fallback_candidate:
						if request_id not in pending:
							pending[request_id] = {"url": url, "status": status, "tried": 0}
						# Try to fetch body immediately (may be empty until loadingFinished)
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
						# If waiting for a meaningful response, only record when decoded is present
						if wait_for_response:
							accepted = False
							if decoded_text:
								# if explicit match, accept; if fallback, inspect payload for expected keys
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
									logger.info("Captured response for %s: %s", url, decoded_text[:1000])
							else:
								# not yet available; leave pending for loadingFinished
								try:
									pending[request_id]["tried"] += 1
								except Exception:
									pass
						else:
							# not waiting mode: accept whatever is available immediately
							if request_id not in seen_request_ids:
								seen_request_ids.add(request_id)
								found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body}
								if decoded_text is not None:
									found_item["decoded"] = decoded_text
								found.append(found_item)
				# Loading finished: try to read body for pending requests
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
						# Now decide whether to append based on wait_for_response
						if wait_for_response:
							if decoded_text:
								if request_id not in seen_request_ids:
									seen_request_ids.add(request_id)
									found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body, "decoded": decoded_text}
									found.append(found_item)
									if log_responses:
										logger.info("Captured response for %s: %s", url, decoded_text[:1000])
						else:
							# not waiting mode: append whatever we can
							if request_id not in seen_request_ids:
								seen_request_ids.add(request_id)
								found_item = {"url": url, "status": status, "requestId": request_id, "body": raw_body}
								if decoded_text is not None:
									found_item["decoded"] = decoded_text
								found.append(found_item)
			except Exception:
				# ignore parse/errors for individual log entries
				continue

		if found:
			break
		time.sleep(poll)

	return found


from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
import random
import urllib.robotparser
import urllib.request
import threading
import signal
from datetime import datetime
import traceback

# Module-level reference to the currently-running WebDriver instance.
# Signal handler will attempt to quit this to unblock blocking calls like driver.get().
_CURRENT_DRIVER = None


def _normalize_postcode_from_url(u: str) -> str:
	"""Return a normalized postcode extracted from a search URL (remove '+' used in template).

	If no postcode is found return empty string.
	"""
	# delegate to browser module when available
	if _browser_mod is not None and hasattr(_browser_mod, "_normalize_postcode_from_url"):
		try:
			return _browser_mod._normalize_postcode_from_url(u)
		except Exception:
			pass
	try:
		if not u or "postcode=" not in u:
			return ""
		p = u.split("postcode=", 1)[1]
		postcode = p.split("&", 1)[0]
		# remove plus signs, percent characters and spaces to normalize
		return postcode.replace("+", "").replace("%", "").replace(" ", "")
	except Exception:
		return ""


def _update_query_param(url: str, key: str, value: str) -> str:
	"""Return url with query param key set to value (preserves other params)."""
	# delegate to browser module when available
	if _browser_mod is not None and hasattr(_browser_mod, "_update_query_param"):
		try:
			return _browser_mod._update_query_param(url, key, value)
		except Exception:
			pass
	try:
		parsed = urlparse(url)
		qs = parse_qs(parsed.query, keep_blank_values=True)
		qs[key] = [str(value)]
		new_q = urlencode(qs, doseq=True)
		return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_q, parsed.fragment))
	except Exception:
		sep = "&" if "?" in url else "?"
		return f"{url}{sep}{key}={value}"


def _build_stock_url(postcode_norm: str, dealer_id: str) -> str:
	# delegate to processing module when available
	if _proc_mod is not None and hasattr(_proc_mod, "_build_stock_url"):
		try:
			return _proc_mod._build_stock_url(postcode_norm, dealer_id)
		except Exception:
			pass
	return (
		"https://www.autotrader.co.uk/cars/retailer/stock?"
		"advertising-location=at_cars&advertising-location=at_profile_cars"
		"&onesearchad=Used&onesearchad=Nearly%20New&onesearchad=New"
		f"&postcode={postcode_norm}&retailerId={dealer_id}&sort=price-asc"
	)


def _find_cursor_in_obj(obj: Any) -> Optional[Dict[str, Any]]:
	"""Recursively search obj for common cursor fields and return the first found as {key: value}.

	Returns None if no cursor-like field is found.
	"""
	# delegate to processing module when available
	if _proc_mod is not None and hasattr(_proc_mod, "_find_cursor_in_obj"):
		try:
			return _proc_mod._find_cursor_in_obj(obj)
		except Exception:
			pass
	cursor_keys = ("nextCursor", "cursor", "endCursor", "after", "afterCursor", "pageCursor", "next", "next_page", "page")
	try:
		if isinstance(obj, dict):
			for k, v in obj.items():
				if k in cursor_keys and v:
					return {k: v}
				# recurse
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


def _find_contact_in_obj(obj: Any) -> Optional[Dict[str, Any]]:
	"""Recursively search obj for likely contact fields and return a dict of findings.

	This is heuristic: it looks for keys containing phone/email/address/contact/postcode
	and returns the first set of matches found.
	"""
	# delegate to browser module when available
	if _browser_mod is not None and hasattr(_browser_mod, "_find_contact_in_obj"):
		try:
			return _browser_mod._find_contact_in_obj(obj)
		except Exception:
			pass
	if obj is None:
		return None
	found: Dict[str, Any] = {}
	try:
		if isinstance(obj, dict):
			for k, v in obj.items():
				kl = str(k).lower()
				if any(tok in kl for tok in ("phone", "telephone", "mobile", "contact", "email", "address", "postcode", "post_code", "post code")):
					found[k] = v
				else:
					sub = _find_contact_in_obj(v)
					if sub:
						for sk, sv in sub.items():
							if sk not in found:
								found[sk] = sv
		elif isinstance(obj, list):
			for item in obj:
				sub = _find_contact_in_obj(item)
				if sub:
					for sk, sv in sub.items():
						if sk not in found:
							found[sk] = sv
	except Exception:
		return None
	return found if found else None


def _extract_contact_from_payload(payload: Any) -> Optional[Dict[str, Any]]:
	"""Try to extract dealer contact details from a product-page API payload.

	This uses heuristics and the recursive search implemented in _find_contact_in_obj.
	"""
	# delegate to browser module when available
	if _browser_mod is not None and hasattr(_browser_mod, "_extract_contact_from_payload"):
		try:
			return _browser_mod._extract_contact_from_payload(payload)
		except Exception:
			pass
	if not payload:
		return None
	try:
		if isinstance(payload, dict):
			for root_key in ("data", "advert", "product", "result", "payload"):
				if root_key in payload and payload[root_key]:
					sub = payload[root_key]
					c = _find_contact_in_obj(sub)
					if c:
						return c
		return _find_contact_in_obj(payload)
	except Exception:
		return None


def _normalize_contact_for_csv(contact: Any) -> Dict[str, Any]:
	"""Return a flattened contact dict suitable for CSV writing.

	Handles cases where the heuristic extractor returns nested containers like
	{'contactDetails': {...}} or {'seller': {'contact': {...}}} by merging
	nested dicts into a single mapping where possible.
	"""
	# delegate to browser module when available
	if _browser_mod is not None and hasattr(_browser_mod, "_normalize_contact_for_csv"):
		try:
			return _browser_mod._normalize_contact_for_csv(contact)
		except Exception:
			pass
	out: Dict[str, Any] = {}
	try:
		if not contact:
			return out

		def pick(d: Dict[str, Any], *keys):
			for k in keys:
				if k in d and d.get(k) not in (None, ""):
					return d.get(k)
			return None

		base: Dict[str, Any] = {}
		if isinstance(contact, dict):
			if isinstance(contact.get("contactDetails"), dict):
				base.update(contact.get("contactDetails") or {})
			if isinstance(contact.get("seller"), dict):
				seller = contact.get("seller") or {}
				if isinstance(seller.get("contact"), dict):
					base.update(seller.get("contact") or {})
				if "id" in seller:
					base.setdefault("advertiserId", seller.get("id"))
				if "name" in seller:
					base.setdefault("advertiserName", seller.get("name"))
				if isinstance(seller.get("location"), dict):
					loc = seller.get("location") or {}
					base.setdefault("advertiserTown", loc.get("town") or loc.get("city"))
					base.setdefault("advertiserCounty", loc.get("county"))
					base.setdefault("advertiserPostcode", loc.get("postcode"))
			for k, v in contact.items():
				if k in ("contactDetails", "seller"):
					continue
				if isinstance(v, dict):
					for ck, cv in v.items():
						base.setdefault(ck, cv)
				else:
					base.setdefault(k, v)

		out["advertiserId"] = pick(base, "advertiserId", "advertiser_id", "id", "sellerId", "dealerId")
		out["advertiserName"] = pick(base, "advertiserName", "advertiser_name", "name", "sellerName")
		out["advertiserAddressOne"] = pick(base, "advertiserAddressOne", "address", "addressOne", "advertiser_address_one")
		out["advertiserTown"] = pick(base, "advertiserTown", "town", "city", "advertiser_town")
		out["advertiserCounty"] = pick(base, "advertiserCounty", "county", "region")
		out["advertiserPostcode"] = pick(base, "advertiserPostcode", "postcode", "postalCode", "post_code")
		out["email"] = pick(base, "email", "contactEmail", "contact_email", "salesEmail")
		out["phoneNumberOne"] = pick(base, "phoneNumberOne", "primaryPhoneNumber", "primaryPhone", "phone", "telephone", "phoneNumber")
		out["website"] = pick(base, "website", "url", "websiteUrl")
		out["overallReviewRating"] = pick(base, "overallReviewRating", "overall_review_rating", "rating")
		out["numberOfReviews"] = pick(base, "numberOfReviews", "number_of_reviews", "reviews", "reviewCount")

		for k in list(out.keys()):
			v = out.get(k)
			if v is None:
				out[k] = ""
			else:
				if not isinstance(v, str):
					try:
						out[k] = str(v)
					except Exception:
						out[k] = ""
	except Exception:
		return {}
	return out


def _process_payload_and_emit(payload: Any, page_url: str, postcode_norm: str) -> Dict[str, Any]:
	"""Parse payload (dict or list), emit per-dealer stock_url JSON lines, and return metadata.

	Returns dict: {"total_pages": int, "cursor": {key: value} | None}
	"""
	# delegate to processing module when available
	if _proc_mod is not None and hasattr(_proc_mod, "_process_payload_and_emit"):
		try:
			return _proc_mod._process_payload_and_emit(payload, page_url, postcode_norm)
		except Exception:
			pass
	total_pages = 1
	cursor_info = None
	emitted_count = 0
	found_dealers: List[Dict[str, Any]] = []
	# helper: recursively search for numeric totals in common keys
	def _find_numeric_total(obj: Any) -> Optional[int]:
		try:
			if isinstance(obj, dict):
				for k, v in obj.items():
					kl = str(k).lower()
					# common total/count keys
					if any(tok in kl for tok in ("total", "count", "results", "hits")) and v not in (None, ""):
						try:
							return int(v)
						except Exception:
							try:
								return int(float(v))
							except Exception:
								pass
					# pageInfo may contain totalPages
					if kl in ("pageinfo", "page_info", "page-info") and isinstance(v, dict):
						tp = v.get("totalPages") or v.get("total_pages") or v.get("total")
						if tp:
							try:
								return int(tp)
							except Exception:
								pass
					# recurse
					res = _find_numeric_total(v)
					if res is not None:
						return res
			elif isinstance(obj, list):
				for it in obj:
					res = _find_numeric_total(it)
					if res is not None:
						return res
		except Exception:
			return None
		return None

	# targeted helper: find a dealerList object containing explicit size and totalElements
	def _find_dealerlist_totals(obj: Any) -> Optional[tuple]:
		"""Return (size, totalElements) if found anywhere in obj, else None.
		This looks specifically for dicts named 'dealerList' (or keys that contain that
		structure) since the post-coded payloads often use that structure.
		"""
		try:
			if isinstance(obj, dict):
				# direct dealerList
				dl = None
				if "dealerList" in obj and isinstance(obj.get("dealerList"), dict):
					dl = obj.get("dealerList")
				# some payloads may embed dealerList under 'dealers' key
				elif "dealers" in obj and isinstance(obj.get("dealers"), dict) and isinstance(obj.get("dealers").get("dealerList"), dict):
					dl = obj.get("dealers").get("dealerList")
				# examine found dealerList
				if isinstance(dl, dict):
					s = dl.get("size")
					# totalElements may appear under several names
					t = dl.get("totalElements") or dl.get("total") or dl.get("totalCount")
					if s not in (None, "") and t not in (None, ""):
						try:
							return (int(s), int(t))
						except Exception:
							try:
								return (int(float(s)), int(float(t)))
							except Exception:
								pass
				# recurse into children
				for v in obj.values():
					res = _find_dealerlist_totals(v)
					if res:
						return res
			elif isinstance(obj, list):
				for it in obj:
					res = _find_dealerlist_totals(it)
					if res:
						return res
		except Exception:
			return None
		return None
	try:
		items = payload if isinstance(payload, list) else [payload]

		# If the payload contains an explicit dealerList.size and totalElements anywhere,
		# prefer that to compute total_pages deterministically (important for post-coded urls).
		try:
			dl_totals = _find_dealerlist_totals(items)
			if dl_totals:
				sz, tot = dl_totals
				if sz and tot:
					try:
						pages_calc = math.ceil(int(tot) / int(sz)) if int(sz) > 0 else 1
						total_pages = max(total_pages, pages_calc)
						logger.debug("Detected dealerList totals: size=%s totalElements=%s -> pages=%s for %s", sz, tot, pages_calc, page_url)
					except Exception:
						# conversion or math error; ignore and continue
						pass
		except Exception:
			# if anything goes wrong while probing dealerList totals, ignore and continue
			pass
		for item in items:
			if not isinstance(item, dict):
				continue

			# try to find the dealers container in several common locations
			dealer_list = item.get("data", {}).get("search", {}).get("dealers")
			if dealer_list is None:
				dealer_list = item.get("data", {}).get("search", {}).get("dealers", {})

			# fallback: scan for the first list-of-dicts under 'data' which likely contains dealers
			if dealer_list is None or (isinstance(dealer_list, (dict, list)) and not dealer_list):
				def _find_first_list_of_dicts(o: Any) -> Optional[List[Dict[str, Any]]]:
					if isinstance(o, dict):
						for k, v in o.items():
							if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
								return v
							res = _find_first_list_of_dicts(v)
							if res:
								return res
					elif isinstance(o, list):
						for it in o:
							res = _find_first_list_of_dicts(it)
							if res:
								return res
					return None

				candidate = _find_first_list_of_dicts(item.get("data") or item)
				if candidate:
					dealer_list = candidate

			dealers: List[Dict[str, Any]] = []
			size = None
			total = None
			if isinstance(dealer_list, dict):
				if "dealerList" in dealer_list:
					dl = dealer_list.get("dealerList") or {}
					if isinstance(dl, dict):
						size = dl.get("size")
						total = dl.get("totalElements") or dl.get("total") or dl.get("totalCount")
						dealers = dl.get("dealers") or []
					elif isinstance(dl, list):
						dealers = dl
				elif "dealers" in dealer_list and isinstance(dealer_list.get("dealers"), list):
					dealers = dealer_list.get("dealers")
					size = dealer_list.get("size")
					total = dealer_list.get("totalElements") or dealer_list.get("total") or dealer_list.get("totalCount")
				else:
					for v in dealer_list.values():
						if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
							dealers = v
							break
			elif isinstance(dealer_list, list):
				dealers = dealer_list

			# sensible defaults / conversions
			try:
				if size in (None, ""):
					size = len(dealers)
				else:
					size = int(size)
			except Exception:
				size = len(dealers)

			# try to find a numeric total in many places if not explicitly provided
			if total in (None, ""):
				total = _find_numeric_total(item)
			try:
				if total is not None:
					total = int(total)
			except Exception:
				total = None

			# If pageInfo contains totalPages, use it to set total_pages directly
			try:
				page_info = None
				if isinstance(item, dict):
					page_info = item.get("pageInfo") or item.get("pageinfo") or item.get("page_info")
					if isinstance(page_info, dict):
						tp = page_info.get("totalPages") or page_info.get("total_pages") or page_info.get("total")
						if tp:
							try:
								total_pages = max(total_pages, int(tp))
							except Exception:
								pass
			except Exception:
				pass

			# compute pages from total/size if possible
			try:
				# If both total and size are known, compute pages
				if size and total:
					pages_calc = math.ceil(int(total) / int(size)) if int(size) > 0 else 1
					logger.debug("Pagination detected: total=%s, size=%s -> pages=%s for %s", total, size, pages_calc, page_url)
					total_pages = max(total_pages, pages_calc)
				else:
					# log what we found for easier debugging
					if logger.isEnabledFor(logging.DEBUG):
						logger.debug("Pagination fields: total=%s, size=%s for %s", total, size, page_url)
			except Exception:
				pass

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
	except Exception:
		logger.debug("_process_payload_and_emit general failure for %s: %s", page_url, sys.exc_info()[1])
	logger.info("Emitted %d dealers for payload at %s", emitted_count, page_url)
	return {
		"total_pages": int(total_pages),
		"cursor": cursor_info,
		"emitted": emitted_count,
		"dealers": found_dealers,
	}



def _open_urls_in_browser(
	urls: List[str],
	headless: bool = False,
	block_images: bool = False,
	driver_path: Optional[str] = None,
	use_webdriver_manager: bool = True,
	implicit_wait: int = 10,
	delay_between: float = 2.0,
	intercept_url_substrings: Optional[List[str]] = None,
	intercept_timeout: float = 8.0,
	log_responses: bool = False,
	progress: Optional[Any] = None,
	# human-like / polite scraping options (all optional; opt-in)
	min_delay: float = 0.5,
	max_delay: float = 2.5,
	jitter: float = 0.15,
	# delays specific to stock->product navigation (human-like)
	stock_min_delay: float = 1.0,
	stock_max_delay: float = 3.0,
	stock_jitter: float = 0.2,
	post_click_wait: float = 2.0,
	rate_limit: Optional[float] = None,  # max requests per minute
	respect_robots: bool = False,
	user_agent: Optional[str] = None,
	log_file: Optional[str] = None,
	re_run: bool = False,
):
	"""Open each URL in a Chrome browser session and optionally capture matching responses.

	If intercept_url_substrings is provided (list of substrings), the function will try to
	capture response bodies whose response URL contains any substring.
	"""
	logger.info("Opening %d urls in browser (headless=%s)", len(urls), headless)
	# ensure output file exists (append-only). Prefer `data/` directory when present.
	out_file_path = _data_path("all_dealers.json")
	try:
		out_file_path.parent.mkdir(parents=True, exist_ok=True)
		if not out_file_path.exists():
			out_file_path.write_text("", encoding="utf-8")
	except Exception:
		logger.debug("Could not ensure output file exists %s: %s", out_file_path, sys.exc_info()[1])

	driver = connect_chrome_driver(
		headless=headless,
		driver_path=driver_path,
		use_webdriver_manager=use_webdriver_manager,
		implicit_wait=implicit_wait,
		enable_performance_logging=bool(intercept_url_substrings),
		# set UA when provided (connect_chrome_driver will accept it)
		user_agent=user_agent,
	)

	# If caller requests blocking images, instruct Chrome via CDP to block
	# common image resource URL patterns. This reduces bandwidth and speeds up
	# navigation for image-heavy pages. We do this after the driver starts.
	if block_images:
		try:
			# Ensure Network domain is enabled before calling setBlockedURLs
			try:
				driver.execute_cdp_cmd("Network.enable", {})
			except Exception:
				pass
			driver.execute_cdp_cmd(
				"Network.setBlockedURLs",
				{
					"urls": [
						"*.png",
						"*.jpg",
						"*.jpeg",
						"*.gif",
						"*.webp",
						"*.svg",
						"*.bmp",
					]
				},
			)
			logger.info("Blocking image requests via Network.setBlockedURLs (png/jpg/jpeg/gif/webp/svg/bmp)")
		except Exception:
			logger.debug("Failed to set blocked URLs for images: %s", sys.exc_info()[1])

	# --- graceful shutdown support ---
	stop_event = threading.Event()

	def _signal_handler(signum, frame):
		# Called in main thread when a signal is received. We mark stop_event
		# and try to quit the Selenium driver from a background thread to
		# interrupt any blocking driver.get() calls so the main loop can
		# continue and shutdown cleanly.
		logger.warning("Received signal %s, will attempt graceful shutdown...", signum)
		stop_event.set()
		def _quit_driver_async():
			try:
				global _CURRENT_DRIVER
				d = _CURRENT_DRIVER
				if d is not None:
					try:
						logger.info("Attempting to quit WebDriver to interrupt blocking calls...")
						d.quit()
						logger.info("WebDriver.quit() called from signal handler thread")
					except Exception:
						logger.debug("Error while quitting driver from signal handler: %s", sys.exc_info()[1])
					# If the webdriver backend (chromedriver) is still running and
					# refusing connections, try to terminate the underlying service
					# process directly to force immediate shutdown.
					try:
						svc = getattr(d, "service", None)
						if svc is not None:
							proc = getattr(svc, "process", None)
							if proc is not None:
								try:
									logger.info("Attempting to kill webdriver service process (pid=%s)", getattr(proc, 'pid', 'unknown'))
									# proc may be a subprocess.Popen-like object
									try:
										proc.kill()
									except AttributeError:
										try:
											proc.terminate()
										except Exception:
											pass
								except Exception:
									logger.debug("Failed to kill webdriver process: %s", sys.exc_info()[1])
					except Exception:
						logger.debug("Failed to inspect/kill webdriver service process: %s", sys.exc_info()[1])
			except Exception:
				logger.debug("Unexpected error in quit thread: %s", sys.exc_info()[1])
			# In case quitting/kill doesn't finish (stubborn hangs), schedule a forced exit
			def _force_exit_later():
				try:
					time.sleep(5)
					if not stop_event.is_set():
						return
					logger.warning("Forcing process exit after timeout to avoid hang")
					os._exit(1)
				except Exception:
					try:
						os._exit(1)
					except Exception:
						pass
			try:
				t_force = threading.Thread(target=_force_exit_later, daemon=True)
				t_force.start()
			except Exception:
				pass
		# Spawn a short-lived thread to perform driver.quit() so the handler returns quickly.
		try:
			t = threading.Thread(target=_quit_driver_async, daemon=True)
			t.start()
		except Exception:
			logger.debug("Failed to spawn driver quit thread: %s", sys.exc_info()[1])
	# register handlers for SIGINT/SIGTERM
	try:
		signal.signal(signal.SIGINT, _signal_handler)
	except Exception:
		pass
	try:
		signal.signal(signal.SIGTERM, _signal_handler)
	except Exception:
		pass

	# structured JSONL log file (optional)
	log_fh = None
	def _write_log(level: str, msg: str, **extra):
		ts = datetime.utcnow().isoformat() + "Z"
		rec = {"ts": ts, "level": level, "msg": msg}
		if extra:
			rec["extra"] = extra
		try:
			if log_fh:
				log_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
				log_fh.flush()
		except Exception:
			# never crash logging
			logger.debug("Failed to write structured log: %s", sys.exc_info()[1])
		# always also send to standard logger
		if level == "info":
			logger.info(msg)
		elif level == "warning":
			logger.warning(msg)
		elif level == "error":
			logger.error(msg)
		else:
			logger.debug(msg)

	if log_file:
		try:
			log_path = Path(log_file)
			log_path.parent.mkdir(parents=True, exist_ok=True)
			log_fh = open(log_path, "a", encoding="utf-8")
			_write_log("info", f"Started structured logging to {log_path}")
		except Exception:
			logger.debug("Failed to open log file %s: %s", log_file, sys.exc_info()[1])

	# If a ProgressTracker instance is provided, use it to resume and checkpoint.
	last_index = 0
	resume_from_index = 1
	if progress:
		try:
			last_completed = int(getattr(progress, "get_last_url_index", lambda: 0)() or 0)
			last_started = int(getattr(progress, "get_last_started_index", lambda: 0)() or 0)
			# If a URL was started but not completed, prefer to resume from that URL
			if last_started and last_started > last_completed:
				resume_from_index = last_started
			else:
				resume_from_index = last_completed + 1
			last_index = resume_from_index - 1
			if last_index > 0:
				logger.info("Resuming from index %d (last_completed=%d, last_started=%d)", resume_from_index, last_completed, last_started)
		except Exception:
			logger.debug("Failed to read progress last indices: %s", sys.exc_info()[1])
	# If no ProgressTracker instance provided, try to read last indices from data/progress.json
	if not progress:
		try:
			pp = _data_path("progress.json")
			if pp.exists():
				with open(pp, "r", encoding="utf-8") as pf:
					_j = json.load(pf) or {}
					last_completed = int(_j.get("last_url_index") or _j.get("lastUrlIndex") or _j.get("last_completed") or 0)
					last_started = int(_j.get("last_started_index") or _j.get("lastStarted") or 0)
					if last_started and last_started > last_completed:
						resume_from_index = last_started
					else:
						resume_from_index = last_completed + 1
					last_index = resume_from_index - 1
					if last_index > 0:
						logger.info("Resuming from index %d (last_completed=%d, last_started=%d) [from progress.json]", resume_from_index, last_completed, last_started)
		except Exception:
			logger.debug("Failed to read data/progress.json for last indices: %s", sys.exc_info()[1])

	# robots.txt parsers cache per-netloc (used only if respect_robots True)
	robots_cache = {}

	# rate limit: compute minimum interval between requests if provided
	min_interval = None
	if rate_limit and rate_limit > 0:
		try:
			min_interval = 60.0 / float(rate_limit)
		except Exception:
			min_interval = None
	last_request_time = 0.0

	# Load processed_ids early so we can avoid collecting already-processed dealers
	processed_ids_global = set()
	if progress:
		try:
			processed_ids_global = set(getattr(progress, "get_all_processed_dealer_ids", lambda: [])() or [])
		except Exception:
			logger.debug("Failed to read processed dealer ids at init: %s", sys.exc_info()[1])
	# If progress instance wasn't provided or returned nothing, try to read the
	# durable progress file `data/progress.json` directly so we can still skip
	# previously-processed dealers even when --progress wasn't passed.
	if not processed_ids_global:
		try:
			pp = _data_path("progress.json")
			if pp.exists():
				with open(pp, "r", encoding="utf-8") as pf:
					_j = json.load(pf)
					if isinstance(_j, dict):
						_ids = _j.get("processed_ids") or _j.get("processedIds") or _j.get("processed")
						if isinstance(_ids, list):
							processed_ids_global = set(map(str, _ids))
		except Exception:
			logger.debug("Failed to read data/progress.json for processed ids: %s", sys.exc_info()[1])

	# prepare re-run collector (in-memory only). Do NOT persist into progress.json here.
	re_run_collected = set()

	# helper: check whether a dealer id is already processed according to the
	# durable progress file (preferred) or the progress instance. This reads the
	# source of truth each time so we don't rely on a potentially-stale in-memory
	# snapshot.
	def _is_processed(dealer_id: str) -> bool:
		# normalize
		sid = str(dealer_id)
		# prefer explicit ProgressTracker when available
		if progress:
			try:
				ids = getattr(progress, "get_all_processed_dealer_ids", lambda: [])() or []
				return sid in set(map(str, ids))
			except Exception:
				logger.debug("progress.get_all_processed_dealer_ids() failed: %s", sys.exc_info()[1])
		# fallback: read data/progress.json directly
		try:
			ppath = _data_path("progress.json")
			if ppath.exists():
				with open(ppath, "r", encoding="utf-8") as pf:
					obj = json.load(pf)
					if isinstance(obj, dict):
						_ids = obj.get("processed_ids") or obj.get("processedIds") or obj.get("processed")
						if isinstance(_ids, list):
							return sid in set(map(str, _ids))
		except Exception:
			logger.debug("Failed to read data/progress.json while checking processed id: %s", sys.exc_info()[1])
		# fallback to in-memory snapshot
		return sid in processed_ids_global

	# helper: persistently mark a dealer as processed (use ProgressTracker when available,
	# otherwise update data/progress.json directly). This ensures --re-run can write
	# processed_ids even when --progress flag wasn't provided.
	def _persist_mark_dealer(sid: str, row: Optional[Dict[str, Any]] = None):
		try:
			if progress:
				try:
					getattr(progress, "mark_dealer_processed", lambda _a, **kw: None)(str(sid), row)
					return
				except Exception:
					logger.debug("progress.mark_dealer_processed failed for %s: %s", sid, sys.exc_info()[1])
			# fallback: write to data/progress.json
		except Exception:
			logger.debug("Unexpected error in _persist_mark_dealer early path: %s", sys.exc_info()[1])
		try:
			ppath = _data_path("progress.json")
			data_obj: Dict[str, Any] = {}
			if ppath.exists():
				try:
					with open(ppath, "r", encoding="utf-8") as pf:
						data_obj = json.load(pf) or {}
				except Exception:
					data_obj = {}
			# ensure processed_ids list exists
			_ids = data_obj.get("processed_ids") or data_obj.get("processedIds") or data_obj.get("processed")
			if not isinstance(_ids, list):
				_ids = []
			# normalize to strings
			_ids_set = set(map(str, _ids))
			if str(sid) not in _ids_set:
				_ids.append(str(sid))
				data_obj["processed_ids"] = _ids
				with open(ppath, "w", encoding="utf-8") as pf:
					json.dump(data_obj, pf, ensure_ascii=False, indent=2)
		except Exception:
			logger.debug("Failed to persist processed id %s to %s: %s", sid, ppath, sys.exc_info()[1])

	# helpers to persist last_started_index / last_url_index when a ProgressTracker
	# instance isn't available. This allows resume behavior even when --progress
	# wasn't passed by updating data/progress.json directly.
	def _persist_set_last_started_index(idx: int):
		if progress:
			try:
				progress.set_last_started_index(idx)
			except Exception:
				logger.debug("Failed to set last_started_index via progress: %s", sys.exc_info()[1])
			return
		# fallback to write to file
		try:
			ppath = _data_path("progress.json")
			obj = {}
			if ppath.exists():
				try:
					with open(ppath, "r", encoding="utf-8") as pf:
						obj = json.load(pf) or {}
				except Exception:
					obj = {}
			obj["last_started_index"] = int(idx)
			with open(ppath, "w", encoding="utf-8") as pf:
				json.dump(obj, pf, ensure_ascii=False, indent=2)
		except Exception:
			logger.debug("Failed to persist last_started_index %s: %s", idx, sys.exc_info()[1])

	def _persist_set_last_url_index(idx: int):
		if progress:
			try:
				progress.set_last_url_index(idx)
			except Exception:
				logger.debug("Failed to set last_url_index via progress: %s", sys.exc_info()[1])
			return
		# fallback to write to file
		try:
			ppath = _data_path("progress.json")
			obj = {}
			if ppath.exists():
				try:
					with open(ppath, "r", encoding="utf-8") as pf:
						obj = json.load(pf) or {}
				except Exception:
					obj = {}
			obj["last_url_index"] = int(idx)
			with open(ppath, "w", encoding="utf-8") as pf:
				json.dump(obj, pf, ensure_ascii=False, indent=2)
		except Exception:
			logger.debug("Failed to persist last_url_index %s: %s", idx, sys.exc_info()[1])

	try:
		# collect unique dealers across all pages/urls during this run
		collected_dealers: Dict[str, Dict[str, Any]] = {}

		# helper to enrich dealers by visiting stock pages and extracting contact details
		def _enrich_and_persist(dealers_map: Dict[str, Dict[str, Any]]):
			"""Enrich the given dealers_map in-place by visiting stock pages and extracting contact info.
			This mirrors the original enrichment logic but operates on the provided map so we can
			process per-postcode (per-URL) dealers end-to-end before moving to the next URL.
			"""
			try:
				if not dealers_map:
					return
				# load set of already-processed dealer ids so we can skip enrichment for them
				processed_ids = set()
				try:
					if progress:
						processed_ids = set(getattr(progress, "get_all_processed_dealer_ids", lambda: [])() or [])
				except Exception:
					logger.debug("Failed to read processed dealer ids: %s", sys.exc_info()[1])
				logger.info("Enriching %d dealers by visiting stock pages to collect contact details (skipping %d already-processed)", len(dealers_map), len(processed_ids))
				# import selenium helpers lazily (driver is already running)
				try:
					from selenium.webdriver.common.by import By
				except Exception:
					By = None

				# XPath for the first vehicle permalink as provided by user
				xpath_first_vehicle = "/html/body/div[3]/main/article/section/div/div/ul[1]/li[1]/div/div[1]/div[1]/div[2]/a[1]"

				for did, dealer in list(dealers_map.items()):
					# skip dealer if already processed according to progress DB
					try:
						if str(did) in processed_ids:
							logger.debug("Skipping enrichment for dealer %s (already processed)", did)
							continue
					except Exception:
						pass
					stock_url = dealer.get("stock_url")
					if not stock_url:
						logger.debug("Dealer %s has no stock_url; skipping", did)
						continue
					try:
						# check graceful stop between dealers
						if stop_event.is_set():
							_write_log("info", f"Graceful stop requested; breaking dealer enrichment loop at dealer {did}")
							break
						logger.info("Visiting stock page for dealer %s -> %s", did, stock_url)
						driver.get(stock_url)
						# allow some initial settle
						time.sleep(0.5)
						vehicle_navigated = False
						try:
							from selenium.webdriver.support.ui import WebDriverWait
							from selenium.webdriver.support import expected_conditions as EC
						except Exception:
							WebDriverWait = None
							EC = None
						if By is not None:
							# Attempt carousel-first path using waits when available
							if WebDriverWait is not None and EC is not None:
								wait = WebDriverWait(driver, 8)
								try:
									carousel = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, '[data-testid="carousel-images"]')))
									a_el = carousel.find_element(By.TAG_NAME, "a")
									driver.execute_script("arguments[0].scrollIntoView({block:'center'});", a_el)
									try:
										a_el.click()
										vehicle_navigated = True
									except Exception:
										try:
											driver.execute_script("arguments[0].click();", a_el)
											vehicle_navigated = True
										except Exception:
											logger.debug("Carousel click failed for dealer %s: %s", did, sys.exc_info()[1])
								except Exception:
									pass
							else:
								# no WebDriverWait/EC available; try direct DOM lookup for carousel
								try:
									carousel = driver.find_element(By.CSS_SELECTOR, '[data-testid="carousel-images"]')
									a_el = carousel.find_element(By.TAG_NAME, "a")
									driver.execute_script("arguments[0].scrollIntoView(true);", a_el)
									try:
										a_el.click()
										vehicle_navigated = True
									except Exception:
										try:
											driver.execute_script("arguments[0].click();", a_el)
											vehicle_navigated = True
										except Exception:
											logger.debug("Carousel click failed (no-wait) for dealer %s: %s", did, sys.exc_info()[1])
								except Exception:
									pass
							# If carousel click did not navigate, try the exact XPath element as a fallback
							if not vehicle_navigated:
								try:
									if WebDriverWait is not None and EC is not None:
										wait = WebDriverWait(driver, 6)
										el = wait.until(EC.presence_of_element_located((By.XPATH, xpath_first_vehicle)))
										driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
										try:
											el.click()
											vehicle_navigated = True
										except Exception:
											try:
												driver.execute_script("arguments[0].click();", el)
												vehicle_navigated = True
											except Exception:
												logger.debug("Exact XPath click failed for dealer %s: %s", did, sys.exc_info()[1])
									else:
										# no waits available — direct find
										el = driver.find_element(By.XPATH, xpath_first_vehicle)
										driver.execute_script("arguments[0].scrollIntoView(true);", el)
										try:
											el.click()
											vehicle_navigated = True
										except Exception:
											try:
												driver.execute_script("arguments[0].click();", el)
												vehicle_navigated = True
											except Exception:
												logger.debug("Exact XPath click failed (no-wait) for dealer %s: %s", did, sys.exc_info()[1])
								except Exception:
									logger.debug("Exact XPath not found for dealer %s: %s", did, sys.exc_info()[1])

						# allow page/network to process
						try:
							base_delay = random.uniform(stock_min_delay, stock_max_delay)
							j = float(stock_jitter or 0.0)
							factor = 1.0 + random.uniform(-j, j) if j else 1.0
							delay_val = max(0.0, base_delay * factor)
							remaining = delay_val
							while remaining > 0:
								if stop_event.is_set():
									_write_log("info", "Graceful stop requested; exiting stock->product pre-click sleep early")
									break
								t = min(0.5, remaining)
								time.sleep(t)
								remaining -= t
						except Exception:
							time.sleep(0.5)
						# allow some post-click wait so the product page has time to fire its API requests
						try:
							remaining = float(post_click_wait or 0.0)
							while remaining > 0:
								if stop_event.is_set():
									_write_log("info", "Graceful stop requested; exiting post-click wait early")
									break
								t = min(0.5, remaining)
								time.sleep(t)
								remaining -= t
						except Exception:
							time.sleep(0.5)
						# capture product-page API responses
						captures = _capture_matching_responses(driver, ["/product-page/v1/advert/"], timeout=6.0, log_responses=log_responses)
						if captures:
							logger.info("Captured %d product-page responses for dealer %s", len(captures), did)
							for c in captures:
								body = c.get("decoded") or c.get("body", "") or ""
								if not body:
									continue
								try:
									payload = json.loads(body)
								except Exception:
									logger.debug("Failed to parse product-page capture for dealer %s: %s", did, sys.exc_info()[1])
									continue
								contact = _extract_contact_from_payload(payload)
								if contact:
									dealer["contact"] = contact
									logger.info("Extracted contact for dealer %s: %s", did, {k: bool(v) for k, v in (contact.items() if isinstance(contact, dict) else {})})
									# --- normalize and persist contact to CSV ---
									try:
										csv_path = _data_path("dealer_contacts.csv")
										normalized = _normalize_contact_for_csv(contact)
										# If some fields are missing, supplement from dealer metadata
										normalized.setdefault("advertiserId", str(normalized.get("advertiserId") or did))
										normalized.setdefault("advertiserName", normalized.get("advertiserName") or dealer.get("name") or "")
										# build row following canonical CSV_FIELDS order
										row = {k: (normalized.get(k) or "") for k in CSV_FIELDS}
										# ensure source_stock_url is present
										row["source_stock_url"] = dealer.get("stock_url") or row.get("source_stock_url") or ""
										logger.info("Normalized contact for dealer %s -> %s", did, {k: bool(v) for k, v in normalized.items()})
										logger.info("Writing CSV row for dealer %s -> %s", did, {k: row.get(k) for k in CSV_FIELDS})
										write_header = not csv_path.exists()
										with open(csv_path, "a", newline="", encoding="utf-8") as cf:
											writer = csv.DictWriter(cf, fieldnames=CSV_FIELDS)
											if write_header:
												writer.writeheader()
											writer.writerow(row)
											# mark dealer processed so future runs skip enrichment for this dealer
											try:
												did_for_progress = str(normalized.get("advertiserId") or did)
												if did_for_progress:
													_persist_mark_dealer(did_for_progress, row)
											except Exception:
												logger.debug("Failed to mark dealer processed %s: %s", did, sys.exc_info()[1])
										# structured logging of saved contact
										try:
											_write_log("info", "Wrote contact CSV", dealer_id=did_for_progress, csv=row.get("source_stock_url"))
										except Exception:
											pass
									except Exception:
										logger.debug("Failed to write contact CSV for dealer %s: %s", did, sys.exc_info()[1])
										break
					except Exception:
						logger.debug("Failed to enrich dealer %s: %s", did, sys.exc_info()[1])
			except Exception:
				logger.exception("Failed to enrich dealers block")

		# Helper: open a list of fpa links (product permalinks) in new tabs.
		# Each link is prefixed with the Autotrader base URL if it appears relative.
		def _open_fpa_links(fpa_links: List[str], base: str = "https://www.autotrader.co.uk"):
			if not fpa_links:
				return
			try:
				orig = driver.current_window_handle
			except Exception:
				orig = None
			seen = set()
			for rel in fpa_links:
				try:
					if not rel:
						continue
					r = str(rel).strip()
					if not r or r in seen:
						continue
					seen.add(r)
					if r.startswith("http://") or r.startswith("https://"):
						full = r
					else:
						if not r.startswith("/"):
							r = "/" + r
						full = base.rstrip("/") + r
					logger.info("Opening product page from fpaLink -> %s", full)
					try:
						driver.execute_script("window.open('');")
						h = driver.window_handles
						driver.switch_to.window(h[-1])
						try:
							driver.get(full)
						except Exception:
							logger.debug("Failed to navigate to fpaLink %s: %s", full, sys.exc_info()[1])
						# close the tab and switch back
						try:
							driver.close()
						except Exception:
							pass
						try:
							if orig and orig in driver.window_handles:
								driver.switch_to.window(orig)
							else:
								driver.switch_to.window(driver.window_handles[0])
						except Exception:
							pass
					except Exception:
						logger.debug("Error opening an fpa_link: %s", sys.exc_info()[1])
				except Exception:
					logger.debug("Error processing fpa_link %s: %s", rel, sys.exc_info()[1])

		for i, u in enumerate(urls, start=1):
			try:
				# skip urls already completed in previous runs
				if last_index and i <= last_index:
					logger.info("[%d/%d] Skipping (already processed): %s", i, len(urls), u)
					continue

				# respect robots.txt if requested
				if respect_robots:
					try:
						parsed = urlparse(u)
						netloc = parsed.netloc
						if netloc not in robots_cache:
							rp = urllib.robotparser.RobotFileParser()
							rp.set_url(f"{parsed.scheme}://{netloc}/robots.txt")
							try:
								rp.read()
							except Exception:
								# if robots cannot be fetched, fallback to allowing
								pass
							robots_cache[netloc] = rp
						else:
							rp = robots_cache[netloc]
						ua_for_check = user_agent or "*"
						if not rp.can_fetch(ua_for_check, u):
							logger.warning("robots.txt disallows fetching %s for user-agent %s; skipping", u, ua_for_check)
							continue
					except Exception:
						logger.debug("robots.txt check failed for %s: %s", u, sys.exc_info()[1])

				# if caller requested graceful stop, break
				if stop_event.is_set():
					_write_log("info", f"Graceful stop requested; breaking URL loop at index {i}")
					break

				# enforce rate limit spacing if requested
				if min_interval:
					elapsed = time.time() - last_request_time
					if elapsed < min_interval:
						sleep_for = min_interval - elapsed
						logger.debug("Rate limiting: sleeping %.2fs before requesting %s", sleep_for, u)
						time.sleep(sleep_for)

				# tiny human-like pre-navigation pause
				try:
					pre_nav = random.uniform(0.05, 0.25)
					time.sleep(pre_nav)
				except Exception:
					pass

				# if caller requested graceful stop, break
				if stop_event.is_set():
					_write_log("info", f"Graceful stop requested; breaking URL loop at index {i} before navigation")
					break

				# record that we're starting this URL so we can resume if interrupted
				_persist_set_last_started_index(i)
				# Always load the explicit first page URL (page=1). Some sites
				# behave differently when ?page=1 is present vs absent, and
				# making it explicit ensures subsequent pagination uses the
				# same URL shape (page=2, page=3, ...).
				page_one_url = _update_query_param(u, "page", 1)
				logger.info("[%d/%d] Loading: %s -> %s", i, len(urls), u, page_one_url)
				try:
					driver.get(page_one_url)
				except Exception:
					logger.debug("Driver.get failed for %s: %s", page_one_url, sys.exc_info()[1])
				last_request_time = time.time()

				if intercept_url_substrings:
					# For post-coded search pages we want to wait until the server
					# returns the RetailerSearch (at-graphql) payload. Use
					# wait_for_response=True so the capture routine polls more
					# aggressively and will return as soon as a matching response
					# is observed (or when the timeout elapses).
					# Initialize page count before attempting captures so we can
					# update it from captures or DOM heuristics below.
					total_pages_overall = 1
					captures = _capture_matching_responses(
						driver,
						intercept_url_substrings,
						timeout=intercept_timeout,
						log_responses=log_responses,
						wait_for_response=True,
					)

					# Process any captures we received. This may update total_pages_overall
					# based on API payloads. Keep local_collected_dealers for later enrichment.
					postcode_norm = _normalize_postcode_from_url(page_one_url)
					local_collected_dealers: Dict[str, Dict[str, Any]] = {}
					local_fpa_links: List[str] = []
					if captures:
						for idx, c in enumerate(captures, start=1):
							raw_text = c.get("decoded") or c.get("body", "") or ""
							if not raw_text:
								logger.debug("Captured entry has empty body for %s", c.get("url"))
								continue
							# parse captured response body in-memory; no disk writes
							try:
								parsed = json.loads(raw_text)
							except Exception:
								parsed = None
							if parsed is None:
								logger.debug("Captured response not JSON for %s", c.get("url"))
								continue
							# emit dealer stock urls and read pages count
							try:
								result = _process_payload_and_emit(parsed, page_one_url, postcode_norm)
								# collect any fpa links returned by the processor so we can open product pages
								try:
									for fl in (result.get("fpa_links") if isinstance(result, dict) else []) or []:
										if fl:
											local_fpa_links.append(fl)
								except Exception:
									logger.debug("Failed to collect fpa_links from processing result: %s", sys.exc_info()[1])
								pages = int(result.get("total_pages", 1)) if isinstance(result, dict) else 1
								total_pages_overall = max(total_pages_overall, pages)
								# merge found dealers into local_collected_dealers (dedupe by dealerId)
								emitted = 0
								for d in (result.get("dealers") if isinstance(result, dict) else []) or []:
									did = d.get("dealerId")
									if not did:
										continue
									dealer_name = d.get("name") or d.get("dealerName") or ""
									if str(did) not in local_collected_dealers:
										local_collected_dealers[str(did)] = d
										logger.info("Found dealerId %s (%s) — collected (deferred processed-check)", did, dealer_name)
									emitted += 1
								if emitted:
									logger.info("Processed capture %s -> emitted %d dealers", c.get("url"), emitted)
								else:
									logger.debug("Processed capture %s -> emitted 0 dealers (skipping)", c.get("url"))
							except Exception:
								logger.debug("Processing capture failed for %s: %s", c.get("url"), sys.exc_info()[1])

							# After processing any captures for the first page, open product pages
							# (fpa_links) in new tabs before attempting to paginate further.
							try:
								if local_fpa_links:
									logger.info("Opening %d product pages from fpa_links for %s", len(local_fpa_links), u)
									_open_fpa_links(local_fpa_links)
							except Exception:
								logger.debug("Failed to open fpa_links for %s: %s", u, sys.exc_info()[1])

					# DOM-based fallback: some pages render the total dealers count in an H1
					# like: <h1 class="...">34 dealer found</h1>. Extract that number and
					# compute pages = ceil(total_dealers / 12). Use the larger of the
					# API-derived pages and DOM-derived pages to decide how far to paginate.
					try:
						from selenium.webdriver.common.by import By
						h1_text = ""
						h1_xpath = "/html/body/div/main/div/article/div[1]/section/div[1]/h1"
						try:
							h_el = driver.find_element(By.XPATH, h1_xpath)
							h1_text = (h_el.text or h_el.get_attribute("textContent") or "").strip()
						except Exception:
							try:
								h_el = driver.find_element(By.CSS_SELECTOR, "article h1")
								h1_text = (h_el.text or h_el.get_attribute("textContent") or "").strip()
							except Exception:
								h1_text = ""
						if h1_text:
							m = re.search(r"(\d[\d,]*)", h1_text)
							if m:
								try:
									total_dealers = int(m.group(1).replace(",", ""))
									dom_pages = math.ceil(total_dealers / 12) if total_dealers > 0 else 1
									if dom_pages > total_pages_overall:
										logger.info("DOM-derived total dealers=%s -> pages=%s (was %s) for %s", total_dealers, dom_pages, total_pages_overall, u)
										total_pages_overall = dom_pages
								except Exception:
									logger.debug("Failed to parse DOM-derived dealers count: %s", sys.exc_info()[1])
					except Exception:
						logger.debug("DOM-based page count extraction failed: %s", sys.exc_info()[1])

					# If we still have only page 1 and interception was requested, use a
					# sensible default to attempt additional pages. This allows paginating
					# even when the first page doesn't produce captures or DOM hints.
					if total_pages_overall <= 1:
						default_pages_when_no_capture = 10
						total_pages_overall = default_pages_when_no_capture

					if total_pages_overall and total_pages_overall > 1:
						# Use the computed total_pages from the first-page captures (if available)
						# as the upper bound for pagination. Also keep a safety cap to avoid
						# runaway pagination in case of malformed responses.
						page_num = 2
						safety_cap = 200
						max_pages_allowed = int(min(total_pages_overall, safety_cap)) if total_pages_overall else safety_cap
						# For each page, try at least twice before giving up on that page
						per_page_attempts = 2
						while page_num <= max_pages_allowed:
								page_url = _update_query_param(u, "page", page_num)
								logger.info("Loading additional page %d for %s -> %s (bound=%d)", page_num, u, page_url, max_pages_allowed)
								# Try the page up to `per_page_attempts` times if captures come back empty
								attempt = 0
								more_caps = None
								while attempt < per_page_attempts:
									try:
										driver.get(page_url)
									except Exception:
										logger.debug("Failed to navigate to page %s for %s (attempt %d): %s", page_num, u, attempt + 1, sys.exc_info()[1])
										# proceed to attempt capture anyway
									more_caps = _capture_matching_responses(
										driver,
										intercept_url_substrings,
										timeout=intercept_timeout,
										log_responses=log_responses,
										wait_for_response=True,
									)
									if more_caps:
										break
									# no captures: retry unless we exhausted attempts
									attempt += 1
									if attempt < per_page_attempts:
										logger.info("No captures for page %d (attempt %d/%d) for %s — retrying...", page_num, attempt, per_page_attempts, u)
										# small backoff before retrying
										time.sleep(1)
								# After attempts, if still no captures, move to next page (do NOT stop entire pagination)
								if not more_caps:
									logger.warning("Page %d for %s produced no captures after %d attempts; skipping to next page", page_num, u, per_page_attempts)
									page_num += 1
									continue

								# Track whether this page produced any dealers
								emitted_this_page = 0
								for mc_idx, mc in enumerate(more_caps, start=1):
									m_raw = mc.get("decoded") or mc.get("body", "") or ""
									if not m_raw:
										logger.debug("Paged capture entry empty for %s", mc.get("url"))
										continue
									# try parse
									try:
										m_parsed = json.loads(m_raw)
									except Exception:
										m_parsed = None
										logger.debug("Failed to parse paged response body for %s: %s", mc.get("url"), sys.exc_info()[1])
									if m_parsed is None:
										continue
									try:
										m_result = _process_payload_and_emit(m_parsed, page_url, postcode_norm)
										# If the paged result includes fpa links, open those product pages now
										try:
											m_fpas = (m_result.get("fpa_links") if isinstance(m_result, dict) else []) or []
											if m_fpas:
												logger.info("Opening %d product pages from paged capture for %s (page %d)", len(m_fpas), u, page_num)
												_open_fpa_links(m_fpas)
										except Exception:
											logger.debug("Failed to open fpa_links from paged capture: %s", sys.exc_info()[1])
										# merge found dealers into collected_dealers (dedupe by dealerId)
										for d in (m_result.get("dealers") if isinstance(m_result, dict) else []) or []:
											did = d.get("dealerId")
											if not did:
												continue
											dealer_name = d.get("name") or d.get("dealerName") or ""
											# merge into local collection; do not check processed status yet
											if str(did) not in local_collected_dealers:
												emitted_this_page += 1
												local_collected_dealers[str(did)] = d
											logger.info("Found dealerId %s (%s) on paged results — collected (deferred processed-check)", did, dealer_name)
										# if the paged response reports a larger total_pages, log but keep paginating
										try:
											if isinstance(m_result, dict):
												reported = int(m_result.get("total_pages", 1))
												if reported > total_pages_overall:
													logger.debug("Paged response reported larger total_pages=%s; previous bound=%s", reported, total_pages_overall)
													total_pages_overall = max(total_pages_overall, reported)
										except Exception:
											pass
									except Exception:
										logger.debug("Failed to process paged capture for %s: %s", mc.get("url"), sys.exc_info()[1])

								# If this page yielded no new dealers, log and continue to next page instead of stopping pagination
								if emitted_this_page == 0:
									logger.info("No dealers emitted on page %d for %s; moving to next page", page_num, u)
									page_num += 1
									continue
								# otherwise advance to next page
								page_num += 1
						# Cursor-based pagination disabled; use page=* only.
						# Record ids for reporting. Defer processed checks until pagination completes
						try:
							to_enrich: Dict[str, Dict[str, Any]] = {}
							for k, v in local_collected_dealers.items():
								if re_run:
									re_run_collected.add(str(k))
								# Only enrich dealers that are NOT in the progress DB (deferred check)
								if not _is_processed(k):
									to_enrich[k] = v
								else:
									logger.info("Skipping enrichment for dealer %s — already processed (deferred check)", k)
							# Enrich only unprocessed dealers
							if to_enrich:
								_enrich_and_persist(to_enrich)
							# merge local results into global collected_dealers for final output/dedup
							for k, v in local_collected_dealers.items():
								collected_dealers[k] = v
						except Exception:
							logger.debug("Failed to enrich/merge local dealers for %s: %s", u, sys.exc_info()[1])

					# small pause to allow page to load and any dynamic content to fire
					# use randomized delay with optional jitter
					try:
						base_delay = random.uniform(min_delay, max_delay)
						j = float(jitter or 0.0)
						factor = 1.0 + random.uniform(-j, j) if j else 1.0
						delay_val = max(0.0, base_delay * factor)
						# allow interruption during long sleeps by sleeping in chunks
						remaining = delay_val
						while remaining > 0:
							if stop_event.is_set():
								_write_log("info", "Graceful stop requested; exiting sleep early")
								break
							t = min(0.5, remaining)
							time.sleep(t)
							remaining -= t
					except Exception:
						# fallback to original behaviour
						time.sleep(delay_between)
				# checkpoint progress after completing this URL (durable write)
				_persist_set_last_url_index(i)
				# if caller requested graceful stop, exit the main URL loop
				if stop_event.is_set():
					_write_log("info", f"Graceful stop requested; finishing after {i} urls")
					break
			except Exception:
				logger.exception("Failed to load url: %s", u)
		logger.info("Finished opening urls")

		# Persistent capture scanning is disabled; rely on in-memory captured responses only
		if not collected_dealers:
			logger.debug("No dealers collected in-memory and persistent capture scanning is disabled")
		# Enrich each collected dealer by visiting its stock page and opening the first vehicle
		# to capture product-page API responses which often contain dealer contact details.
		# If `re_run` is True we only want to log dealerIds and skip enrichment/navigation.
		try:
			if re_run:
				# no persistence: the user requested not to populate files; just log counts
				logger.info("Re-run mode finished: collected %d unique dealer ids (in-memory)", len(re_run_collected.union(map(str, collected_dealers.keys()))))

			# proceed to enrichment only if we have dealers to enrich
			if collected_dealers:
				# load set of already-processed dealer ids so we can skip enrichment for them
				processed_ids = set()
				try:
					if progress:
						processed_ids = set(getattr(progress, "get_all_processed_dealer_ids", lambda: [])() or [])
				except Exception:
					logger.debug("Failed to read processed dealer ids: %s", sys.exc_info()[1])
				logger.info("Enriching %d dealers by visiting stock pages to collect contact details (skipping %d already-processed)", len(collected_dealers), len(processed_ids))
				# import selenium helpers lazily (driver is already running)
				try:
					from selenium.webdriver.common.by import By
				except Exception:
					By = None

				# XPath for the first vehicle permalink as provided by user
				xpath_first_vehicle = "/html/body/div[3]/main/article/section/div/div/ul[1]/li[1]/div/div[1]/div[1]/div[2]/a[1]"

				for did, dealer in list(collected_dealers.items()):
					# skip dealer if already processed according to progress DB
					try:
						if str(did) in processed_ids:
							logger.debug("Skipping enrichment for dealer %s (already processed)", did)
							continue
					except Exception:
						pass
					stock_url = dealer.get("stock_url")
					if not stock_url:
						logger.debug("Dealer %s has no stock_url; skipping", did)
						continue
					try:
						# check graceful stop between dealers
						if stop_event.is_set():
							_write_log("info", f"Graceful stop requested; breaking dealer enrichment loop at dealer {did}")
							break
						logger.info("Visiting stock page for dealer %s -> %s", did, stock_url)
						driver.get(stock_url)
						# priority: click the first anchor inside the carousel wrapper [data-testid="carousel-images"].
						# If that fails, fall back to the exact XPath provided by the user.
						time.sleep(0.5)
						vehicle_navigated = False
						# Try to use WebDriverWait/expected_conditions if available for reliability
						try:
							from selenium.webdriver.support.ui import WebDriverWait
							from selenium.webdriver.support import expected_conditions as EC
						except Exception:
							WebDriverWait = None
							EC = None
						if By is not None:
								# Attempt carousel-first path using waits when available
								if WebDriverWait is not None and EC is not None:
									wait = WebDriverWait(driver, 8)
									try:
										carousel = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, '[data-testid="carousel-images"]')))
										# find first anchor inside carousel
										a_el = carousel.find_element(By.TAG_NAME, "a")
										driver.execute_script("arguments[0].scrollIntoView({block:'center'});", a_el)
										try:
											a_el.click()
											vehicle_navigated = True
										except Exception:
											# JS click fallback on the same element
											try:
												driver.execute_script("arguments[0].click();", a_el)
												vehicle_navigated = True
											except Exception:
												logger.debug("Carousel click failed for dealer %s: %s", did, sys.exc_info()[1])
									except Exception:
										# carousel not found or no anchor -- fall back to exact XPath below
										pass
								else:
									# no WebDriverWait/EC available; try direct DOM lookup for carousel
									try:
										carousel = driver.find_element(By.CSS_SELECTOR, '[data-testid="carousel-images"]')
										a_el = carousel.find_element(By.TAG_NAME, "a")
										driver.execute_script("arguments[0].scrollIntoView(true);", a_el)
										try:
											a_el.click()
											vehicle_navigated = True
										except Exception:
											try:
												driver.execute_script("arguments[0].click();", a_el)
												vehicle_navigated = True
											except Exception:
												logger.debug("Carousel click failed (no-wait) for dealer %s: %s", did, sys.exc_info()[1])
									except Exception:
										# carousel not present; continue to exact XPath fallback
										pass
								# If carousel click did not navigate, try the exact XPath element as a fallback
								if not vehicle_navigated:
									try:
										if WebDriverWait is not None and EC is not None:
											wait = WebDriverWait(driver, 6)
											el = wait.until(EC.presence_of_element_located((By.XPATH, xpath_first_vehicle)))
											driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
											try:
												el.click()
												vehicle_navigated = True
											except Exception:
												try:
													driver.execute_script("arguments[0].click();", el)
													vehicle_navigated = True
												except Exception:
													logger.debug("Exact XPath click failed for dealer %s: %s", did, sys.exc_info()[1])
										else:
											# no waits available — direct find
											el = driver.find_element(By.XPATH, xpath_first_vehicle)
											driver.execute_script("arguments[0].scrollIntoView(true);", el)
											try:
												el.click()
												vehicle_navigated = True
											except Exception:
												try:
													driver.execute_script("arguments[0].click();", el)
													vehicle_navigated = True
												except Exception:
													logger.debug("Exact XPath click failed (no-wait) for dealer %s: %s", did, sys.exc_info()[1])
									except Exception:
										logger.debug("Exact XPath not found for dealer %s: %s", did, sys.exc_info()[1])
						# end carousel/exact click attempts

						# allow page/network to process
						# wait a short time to let dynamic content settle before attempting clicks
						# Use the specialized stock->product delay window here which is larger than
						# the generic inter-navigation delay to reduce risk of being rate-limited.
						try:
							base_delay = random.uniform(stock_min_delay, stock_max_delay)
							j = float(stock_jitter or 0.0)
							factor = 1.0 + random.uniform(-j, j) if j else 1.0
							delay_val = max(0.0, base_delay * factor)
							# allow interruption during long sleeps by sleeping in chunks
							remaining = delay_val
							while remaining > 0:
								if stop_event.is_set():
									_write_log("info", "Graceful stop requested; exiting stock->product pre-click sleep early")
									break
								t = min(0.5, remaining)
								time.sleep(t)
								remaining -= t
						except Exception:
							# fallback tiny sleep
							time.sleep(0.5)
						# allow some post-click wait so the product page has time to fire its API requests
						try:
							remaining = float(post_click_wait or 0.0)
							while remaining > 0:
								if stop_event.is_set():
									_write_log("info", "Graceful stop requested; exiting post-click wait early")
									break
								t = min(0.5, remaining)
								time.sleep(t)
								remaining -= t
						except Exception:
							# fallback
							time.sleep(0.5)
						# capture product-page API responses
						captures = _capture_matching_responses(driver, ["/product-page/v1/advert/"], timeout=6.0, log_responses=log_responses)
						if captures:
							logger.info("Captured %d product-page responses for dealer %s", len(captures), did)
							for c in captures:
								body = c.get("decoded") or c.get("body", "") or ""
								if not body:
									continue
								try:
									payload = json.loads(body)
								except Exception:
									logger.debug("Failed to parse product-page capture for dealer %s: %s", did, sys.exc_info()[1])
									continue
								contact = _extract_contact_from_payload(payload)
								if contact:
									dealer["contact"] = contact
									logger.info("Extracted contact for dealer %s: %s", did, {k: bool(v) for k, v in (contact.items() if isinstance(contact, dict) else {})})
										# --- normalize and persist contact to CSV ---
									try:
										csv_path = _data_path("dealer_contacts.csv")
										normalized = _normalize_contact_for_csv(contact)
										# If some fields are missing, supplement from dealer metadata
										normalized.setdefault("advertiserId", str(normalized.get("advertiserId") or did))
										normalized.setdefault("advertiserName", normalized.get("advertiserName") or dealer.get("name") or "")
										# build row following canonical CSV_FIELDS order
										row = {k: (normalized.get(k) or "") for k in CSV_FIELDS}
										# ensure source_stock_url is present
										row["source_stock_url"] = dealer.get("stock_url") or row.get("source_stock_url") or ""
										# debug log the normalized contact and final CSV row
										logger.info("Normalized contact for dealer %s -> %s", did, {k: bool(v) for k, v in normalized.items()})
										logger.info("Writing CSV row for dealer %s -> %s", did, {k: row.get(k) for k in CSV_FIELDS})
										write_header = not csv_path.exists()
										with open(csv_path, "a", newline="", encoding="utf-8") as cf:
											writer = csv.DictWriter(cf, fieldnames=CSV_FIELDS)
											if write_header:
												writer.writeheader()
											writer.writerow(row)
											# mark dealer processed so future runs skip enrichment for this dealer
											try:
												did_for_progress = str(normalized.get("advertiserId") or did)
												if did_for_progress:
													_persist_mark_dealer(did_for_progress, row)
											except Exception:
												logger.debug("Failed to mark dealer processed %s: %s", did, sys.exc_info()[1])
										# structured logging of saved contact
										try:
											_write_log("info", "Wrote contact CSV", dealer_id=did_for_progress, csv=row.get("source_stock_url"))
										except Exception:
											pass
									except Exception:
										logger.debug("Failed to write contact CSV for dealer %s: %s", did, sys.exc_info()[1])
									break
					# end per-dealer attempts
					except Exception:
						logger.debug("Failed to enrich dealer %s: %s", did, sys.exc_info()[1])

			# Write deduplicated and enriched collected dealers as a single JSON array (overwrite)
			final_list = list(collected_dealers.values())
			with out_file_path.open("w", encoding="utf-8") as fh:
				json.dump(final_list, fh, ensure_ascii=False, indent=2)
			logger.info("Wrote %d unique dealers to %s", len(final_list), out_file_path)
		except Exception:
			logger.exception("Failed to write output file %s", out_file_path)
	finally:
		try:
			driver.quit()
		except Exception:
			pass


def _cli_main():
	parser = argparse.ArgumentParser()
	parser.add_argument("--construct", action="store_true", help="Construct dealer URLs from postcode JSON and write to output JSON")
	parser.add_argument("--input", help="Input postcode JSON path (defaults to uk_postcodes_1mi_nonoverlap.json in this folder)")
	parser.add_argument("--output", help="Output JSON path to write constructed URLs (defaults to dealer_urls.json)")
	parser.add_argument("--template", help="URL template with '*' placeholder for postcode")
	parser.add_argument("--headless", action="store_true", help="Run browser in headless mode when opening URLs")
	parser.add_argument("--delay", type=float, default=2.0, help="Seconds to wait between navigations")
	parser.add_argument("--intercept", action="store_true", help="Attempt to capture at-graphql responses while loading pages")
	parser.add_argument("--log-responses", action="store_true", help="When intercepting, print full captured responses as JSON lines to stdout")
	parser.add_argument("--progress", action="store_true", help="Enable durable progress tracking (optional)")
	parser.add_argument("--progress-db", help="Path to progress DB file (optional)")
	parser.add_argument("--min-delay", type=float, default=0.5, help="Minimum random delay (seconds) between navigations when human-like mode is enabled")
	parser.add_argument("--max-delay", type=float, default=2.5, help="Maximum random delay (seconds) between navigations when human-like mode is enabled")
	parser.add_argument("--jitter", type=float, default=0.15, help="Fractional jitter to apply to delays (e.g., 0.15 = +/-15%%)")
	parser.add_argument("--stock-min-delay", type=float, default=1.0, help="Minimum delay (seconds) between loading stock page and interacting to open a product page")
	parser.add_argument("--stock-max-delay", type=float, default=3.0, help="Maximum delay (seconds) between loading stock page and interacting to open a product page")
	parser.add_argument("--stock-jitter", type=float, default=0.2, help="Jitter fraction for stock->product delay")
	parser.add_argument("--post-click-wait", type=float, default=2.0, help="Seconds to wait after clicking into a product page before capturing product-page API responses")
	parser.add_argument("--rate-limit", type=float, help="Max requests per minute (optional)")
	parser.add_argument("--respect-robots", action="store_true", help="Respect robots.txt (opt-in)")
	parser.add_argument("--user-agent", help="Custom User-Agent string to use for the browser (opt-in)")
	parser.add_argument("--log-file", help="Path to structured JSONL log file to write events to (optional)")
	parser.add_argument("--re-run", action="store_true", help="Collect dealerIds only and skip stock navigation (re-run mode)")
	parser.add_argument("--dealers", action="store_true", help="Run the lightweight dealers entrypoint (modules/dealers_cli.py)")
	parser.add_argument("--vehicles", action="store_true", help="Run vehicle-level capture (modules/vehicles_runner.py)")
	parser.add_argument("--vehicle_scraper", action="store_true", help="Run the new vehicle scraper (modules/vehicles_scraper.py)")
	parser.add_argument("--vehicle-url", help="Single dealer first-page URL for --vehicle_scraper (skips interactive prompt and data/post_coded_urls.json)")
	parser.add_argument("--driver-path", help="Optional explicit chromedriver executable path for Selenium")
	parser.add_argument("--google_search", action="store_true", help="Run a Google search via modules/google_search.py")
	parser.add_argument("--google_query", help="Query string to pass to google_search (e.g. \"site:autotrader.co.uk/dealers auckland\")")
	parser.add_argument("--google_use_requests", action="store_true", help="Force requests-based Google scraping (avoid Selenium/webdriver)")
	parser.add_argument("--google_n", type=int, default=5, help="Number of Google results to return")
	parser.add_argument("--google_towns_limit", type=int, default=0, help="Limit number of towns to search from data/towns.json (0 = no limit)")
	parser.add_argument("--google_pause", type=float, default=0.5, help="Seconds to wait between town queries when auto-generating from towns.json")
	parser.add_argument("--location", action="store_true", help="Run location helper (modules/location.py)")
	args = parser.parse_args()

	# If the user runs `py main.py` with no explicit intercept/log flags, enable them by default
	# so the plain invocation captures and prints responses. If the user explicitly provided
	# --intercept or --log-responses on the command line, their choices take precedence.
	if not any(flag in sys.argv for flag in ("--intercept", "--log-responses", "--construct")):
		args.intercept = True
		# Only set log_responses if the flag exists on the parser (it should), otherwise ignore
		if hasattr(args, "log_responses"):
			args.log_responses = True

	# If the user explicitly asked for the lightweight dealers module, run it and exit.
	if getattr(args, "vehicles", False):
		try:
			from modules import vehicles_runner as _vehicles_cli
			code = _vehicles_cli.run_vehicles(args)
			# early return from CLI main; do not continue with normal open flow
			return
		except Exception:
			logger.exception("Failed to run vehicles_runner: %s", sys.exc_info()[1])
			return

	if getattr(args, "vehicle_scraper", False):
		try:
			from modules import vehicles_scraper as _vs
			code = _vs.run_from_args(args)
			# early return from CLI main; do not continue with normal open flow
			return
		except Exception:
			logger.exception("Failed to run vehicles_scraper: %s", sys.exc_info()[1])
			return

	if getattr(args, "google_search", False):
		try:
			from modules import google_search as _gs
			q = getattr(args, "google_query", None)
			n = int(getattr(args, "google_n", 5) or 5)
			if not q:
				# No explicit query: attempt to auto-generate queries from data/towns.json
				towns_path = _data_path("towns.json")
				if towns_path.exists():
					try:
						with towns_path.open("r", encoding="utf-8") as tf:
							towns = json.load(tf)
					except Exception:
						logger.debug("Failed to read towns.json: %s", sys.exc_info()[1])
						towns = []
					if isinstance(towns, list) and towns:
						limit = int(getattr(args, 'google_towns_limit', 0) or 0)
						pause = float(getattr(args, 'google_pause', 0.5) or 0.5)
						from modules import google_search as _gs
						count = 0
						for t in towns:
							if limit and count >= limit:
								break
							try:
								town = str(t).strip()
								if not town:
									continue
								query = f"site:autotrader.co.uk/dealers {town}"
								# choose requests-based fallback when requested to avoid starting Selenium
								if getattr(args, 'google_use_requests', False):
									res = _gs._search_requests(query, num_results=n, lang='en', sleep=getattr(args, 'google_pause', 0.5))
								else:
									res = _gs.search_with_driver(query, num_results=n, headless=bool(getattr(args, 'headless', True)))
								for r in res:
									out = {"town": town, "query": query, "title": r.get("title"), "link": r.get("link"), "snippet": r.get("snippet")}
									print(json.dumps(out, ensure_ascii=False))
								# polite pause between town queries
								time.sleep(pause)
								count += 1
							except Exception:
								logger.debug("Failed google search for town %s: %s", t, sys.exc_info()[1])
						return
				# fallback: open google in browser if towns.json missing or empty
				try:
					import webbrowser
					webbrowser.open_new_tab("https://www.google.com")
					logger.info("Opened browser tab to https://www.google.com")
				except Exception:
					logger.exception("Failed to open browser to Google: %s", sys.exc_info()[1])
				return
			# reuse headless toggle from args; when headless True we run headless
			# Allow forcing the lightweight requests-based scraper to avoid launching Selenium
			if getattr(args, 'google_use_requests', False):
				res = _gs._search_requests(q, num_results=n, lang='en', sleep=0.0)
			else:
				res = _gs.search_with_driver(q, num_results=n, headless=bool(getattr(args, 'headless', True)))
			# print results as JSON lines for easy consumption
			try:
				for r in res:
					print(json.dumps(r, ensure_ascii=False))
			except Exception:
				# fallback plain printing
				for r in res:
					print(r)
			return
		except Exception:
			logger.exception("Failed to run google_search: %s", sys.exc_info()[1])
			return

	if getattr(args, "dealers", False):
		try:
			from modules import dealers_cli as _dealers_cli
			code = _dealers_cli.run_dealers(args)
			# early return from CLI main; do not continue with normal open flow
			return
		except Exception:
			logger.exception("Failed to run dealers_cli: %s", sys.exc_info()[1])
			return

	if getattr(args, "location", False):
		try:
			# When --location is requested, behave as-before but open the generated
			# URLs by default (no separate --location-open flag required).
			setattr(args, "location_open", True)
			from modules import location as _location_cli
			# run the location helper which will read data/location.json and
			# produce data/post_coded_urls.json (or use --input/--output if provided).
			_location_cli.run_location(args)
			return
		except Exception:
			logger.exception("Failed to run location module: %s", sys.exc_info()[1])
			return

	if args.construct:
		try:
			out = construct_dealer_urls(input_json=args.input, output_json=args.output, template_url=args.template)
			print(f"Wrote constructed URLs to: {out}")
		except Exception as e:
			logger.exception("Failed to construct URLs: %s", e)
		return

	# When not constructing, load urls from a URL list file.
	# Priority: --output if provided, else prefer `post_coded_urls.json` when present,
	# otherwise fall back to `dealer_urls.json` for backwards compatibility.
	base_dir = Path(__file__).parent
	if args.output:
		urls_path = Path(args.output)
	else:
		candidate_postcoded = DATA_DIR / "post_coded_urls.json"
		candidate_dealer = DATA_DIR / "dealer_urls.json"
		if candidate_postcoded.exists():
			urls_path = candidate_postcoded
		else:
			urls_path = candidate_dealer
	if not urls_path.exists():
		logger.warning("No url file found at %s; nothing to open.", urls_path)
		return

	try:
		with urls_path.open("r", encoding="utf-8") as fh:
			urls = json.load(fh)
	except Exception as e:
		logger.exception("Failed to read urls file %s: %s", urls_path, e)
		return

	if not isinstance(urls, list) or len(urls) == 0:
		logger.warning("Url file %s is empty or not a list; nothing to open.", urls_path)
		return

	# decide whether to intercept the at-graphql RetailerSearch responses
	intercept_subs = None
	if args.intercept:
		intercept_subs = ["/at-graphql", "opname=RetailerSearch"]

	# optional progress tracker (enabled only when --progress supplied)
	progress_inst = None
	if getattr(args, "progress", False):
		try:
			from progress import ProgressTracker
			pdb = Path(args.progress_db) if args.progress_db else None
			progress_inst = ProgressTracker(pdb) if pdb else ProgressTracker()
		except Exception:
			logger.debug("Failed to initialize progress tracker: %s", sys.exc_info()[1])

	_open_urls_in_browser(
		urls,
		headless=args.headless,
		delay_between=args.delay,
		intercept_url_substrings=intercept_subs,
		log_responses=getattr(args, 'log_responses', False),
		progress=progress_inst,
		min_delay=args.min_delay,
		max_delay=args.max_delay,
		jitter=args.jitter,
		stock_min_delay=args.stock_min_delay,
		stock_max_delay=args.stock_max_delay,
		stock_jitter=args.stock_jitter,
		post_click_wait=args.post_click_wait,
		rate_limit=args.rate_limit,
		respect_robots=getattr(args, 'respect_robots', False),
		user_agent=getattr(args, 'user_agent', None),
		log_file=getattr(args, 'log_file', None),
		re_run=getattr(args, 're_run', False),
	)
	# close progress DB if created
	if progress_inst:
		try:
			progress_inst.close()
		except Exception:
			pass


if __name__ == "__main__":
	_cli_main()





