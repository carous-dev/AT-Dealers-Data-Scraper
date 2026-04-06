"""Utility to create a Chrome WebDriver connection.

This module exposes `connect_chrome_driver` which returns a configured
selenium.webdriver.Chrome instance. The function prefers a local
`driver_path` if provided, otherwise it can download a matching driver
using `webdriver-manager` when `use_webdriver_manager=True`.

Usage example:
	from main import connect_chrome_driver
	driver = connect_chrome_driver(headless=True)
	driver.get('https://example.com')
	print(driver.title)
	driver.quit()
"""

from typing import Optional, Dict
import logging
import json
import time
import base64
import re
import random
import string
import hashlib
import hmac
import time
import requests

from selenium import webdriver

# Load environment configuration (optional: python-dotenv)
try:
	from dotenv import load_dotenv
	load_dotenv()
except Exception:
	# dotenv isn't installed; rely on existing environment variables
	pass

import os

# Configurable target API base URL (can be set via .env or environment variable TARGET_API)
TARGET_API = os.environ.get(
	"TARGET_API",
	"https://bespoke.carous.co.uk/cargenie/wp-json/carous/v1/sync",
)

# Configurable dealer listing URL (set DEALER_LISTING_URL in .env or env vars)
DEALER_LISTING_URL = os.environ.get(
	"DEALER_LISTING_URL",
	"https://www.autotrader.co.uk/cars/retailer/stock?advertising-location=at_cars&advertising-location=at_profile_cars&onesearchad=Used&onesearchad=Nearly%20New&onesearchad=New&postcode=SL64BY&retailerId=10018573&sort=price-asc",
)

# Optional: limit how many vehicles to collect (env var LIMIT). If not set or invalid, no limit.
_limit_env = os.environ.get("LIMIT")
LIMIT: int | None
try:
	LIMIT = int(_limit_env) if _limit_env not in (None, "") else None
	if LIMIT is not None and LIMIT <= 0:
		LIMIT = None
except Exception:
	LIMIT = None

def generate_signature(timestamp: int, secret_key: str = "38d1a207558faaee96fd318ab505b8a4179626824bf63680d0b86378aa09d640") -> str:
    """Generate AutoTrader signature for API requests.
    
    Args:
        timestamp: Unix timestamp for the request
        secret_key: Secret key for signing
        
    Returns:
        Signature string in format: t=timestamp,v1=hash
    """
    message = f"t={timestamp}"
    signature = hmac.new(
        secret_key.encode(),
        message.encode(),
        hashlib.sha256
    ).hexdigest()
    return f"{message},v1={signature}"

def generate_random_vin():
    """Generate a random but valid-looking VIN number."""
    # WMI (World Manufacturer Identifier) - first 3 characters
    # Using common manufacturer codes
    wmi_options = ['WVW', 'WBA', 'WDD', 'WAU', 'TMB']  # VW, BMW, Mercedes, Audi, Skoda
    wmi = random.choice(wmi_options)
    
    # VDS (Vehicle Descriptor Section) - positions 4-9
    # Using common patterns with letters and numbers
    vds = ''.join(random.choices(string.ascii_uppercase + string.digits, k=5))
    # Add a check digit at position 9 (just using random for this example)
    vds += random.choice(string.digits)
    
    # VIS (Vehicle Identifier Section) - positions 10-17
    # Year character at position 10 (using common year codes)
    year_chars = 'ABCDEFGHJKLMNPRSTVWXY123456789'  # excludes I,O,Q,U,Z,0
    vis = random.choice(year_chars)
    # Plant code at position 11
    vis += random.choice(string.ascii_uppercase)
    # Serial number positions 12-17
    vis += ''.join(random.choices(string.digits, k=5))
    
    return wmi + vds + vis
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options

try:
	# webdriver-manager is optional but recommended
	from webdriver_manager.chrome import ChromeDriverManager
except Exception:  # pragma: no cover - optional dependency
	ChromeDriverManager = None

logger = logging.getLogger(__name__)


def connect_chrome_driver(
	headless: bool = True,
	driver_path: Optional[str] = None,
	use_webdriver_manager: bool = True,
	implicit_wait: int = 10,
	experimental_options: Optional[Dict] = None,
 	enable_performance_logging: bool = False,
) -> webdriver.Chrome:
	"""Create and return a Chrome WebDriver.

	Args:
		headless: Whether to run Chrome in headless mode.
		driver_path: Absolute path to an existing chromedriver binary. If
			provided this will be used instead of downloading one.
		use_webdriver_manager: If True and `driver_path` is not provided,
			attempt to download a compatible driver via webdriver-manager.
		implicit_wait: Seconds to set for `driver.implicitly_wait`.
		experimental_options: Optional dict of experimental options passed to
			`options.add_experimental_option(key, value)`.

	Returns:
		An instance of `selenium.webdriver.Chrome` ready for use.

	Raises:
		RuntimeError: If no driver binary is available and webdriver-manager
			is not installed or disabled.
	"""

	options = Options()
	# Use the newer headless argument for compatibility
	if headless:
		# Newer Chrome versions support `--headless=new`; fallback to --headless
		options.add_argument("--headless=new")
	options.add_argument("--disable-gpu")
	options.add_argument("--no-sandbox")
	options.add_argument("--disable-dev-shm-usage")
	options.add_argument("--window-size=1920,1080")

	if experimental_options:
		for k, v in experimental_options.items():
			options.add_experimental_option(k, v)

	# Optionally enable performance logging so we can inspect network events
	if enable_performance_logging:
		# Instruct Chrome to capture performance (CDP) logs
		options.set_capability("goog:loggingPrefs", {"performance": "ALL"})

	# Decide which driver binary to use
	executable_path = None
	if driver_path:
		executable_path = driver_path
	elif use_webdriver_manager:
		if ChromeDriverManager is None:
			raise RuntimeError(
				"webdriver-manager not available; install it or provide driver_path"
			)
		executable_path = ChromeDriverManager().install()
	else:
		raise RuntimeError(
			"No driver_path provided and webdriver_manager disabled."
		)

	service = Service(executable_path=executable_path)

	logger.info("🚀 Starting Chrome...")
	driver = webdriver.Chrome(service=service, options=options)
	driver.implicitly_wait(implicit_wait)
	return driver


def inject_inpage_capture_hook(driver: webdriver.Chrome) -> None:
	"""Inject JS into the page context to capture fetch/XHR responses.

	This creates `window.__capturedResponses` and overrides `fetch` and
	`XMLHttpRequest` to push response details (url, status, headers, body)
	into that array. Call this before navigation so subsequent network
	activity is recorded.
	"""

	js = r"""
	(function(){
		if(window.__capturedResponses) return;
		window.__capturedResponses = [];

		// Patch fetch
		const _fetch = window.fetch;
		window.fetch = function(){
			const args = arguments;
			return _fetch.apply(this, args).then(async function(resp){
				try{
					const clone = resp.clone();
					const text = await clone.text().catch(()=>null);
					const headers = [];
					try{ for(const pair of clone.headers.entries()) headers.push(pair); }catch(e){}
					window.__capturedResponses.push({url: resp.url, status: resp.status, headers: headers, body: text});
				}catch(e){
					window.__capturedResponses.push({url: resp.url, error: String(e)});
				}
				return resp;
			});
		};

		// Patch XMLHttpRequest
		const _XHR = window.XMLHttpRequest;
		function XHRProxy(){
			const xhr = new _XHR();
			const open = xhr.open;
			let _url = null;
			xhr.open = function(method, url){ _url = url; return open.apply(this, arguments); };
			xhr.addEventListener('load', function(){
				try{
					window.__capturedResponses.push({url: _url, status: xhr.status, body: xhr.responseText});
				}catch(e){ window.__capturedResponses.push({url: _url, error: String(e)}); }
			});
			return xhr;
		}
		try{ window.XMLHttpRequest = XHRProxy; }catch(e){}
	})();
	"""

	try:
		driver.execute_script(js)
	except Exception:
		logger.exception("Failed to inject in-page capture hook")


def capture_response_via_inpage(driver: webdriver.Chrome, target_substring: str, timeout: int = 30, poll_interval: float = 1.0) -> Optional[str]:
	"""Poll window.__capturedResponses for an entry whose URL contains target_substring.

	Requires `inject_inpage_capture_hook` to have been called before navigation.
	"""
	deadline = time.time() + timeout
	while time.time() < deadline:
		try:
			results = driver.execute_script("return window.__capturedResponses || [];")
		except Exception:
			results = []

		if results:
			for entry in results:
				url = entry.get("url") if isinstance(entry, dict) else None
				if url and target_substring in url:
					body = entry.get("body") if isinstance(entry, dict) else None
					if body is None:
						body = entry.get("error") if isinstance(entry, dict) else None
					return body

		time.sleep(poll_interval)

	return None


def scroll_to_bottom(driver: webdriver.Chrome, target_url: str, scroll_delay: float = 0.5, step_pixels: int = 300) -> list[str]:
	"""Smoothly scroll to the bottom of the page while tracking responses.
	
	Args:
		driver: The WebDriver instance
		target_url: URL substring to match in responses
		scroll_delay: Seconds to wait between scroll steps
		step_pixels: How many pixels to scroll in each step
		
	Returns:
		List of all captured response bodies
	"""
	# Get initial scroll height
	last_height = driver.execute_script("return document.body.scrollHeight")
	all_responses = []
	seen_request_ids = set()
	last_response_time = time.time()
	response_timeout = 10  # Maximum seconds to wait for a response after detecting a request
	
	# For listings query, we'll match any URL containing the opname
	is_listings_query = "SearchResultsListingsGridQuery" in target_url
	
	def check_for_response(wait_for_response=False):
		"""Check for new responses in both CDP and in-page capture.
		Returns True if a new response was captured."""
		nonlocal last_response_time
		deadline = time.time() + (response_timeout if wait_for_response else 0)
		
		while True:
			# Check CDP logs
			try:
				logs = driver.get_log("performance")
				for entry in logs:
					try:
						message = json.loads(entry.get("message", "{}"))
						msg = message.get("message") or {}
						method = msg.get("method")
						params = msg.get("params") or {}
						
						if method != "Network.responseReceived":
							continue
							
						response = params.get("response") or {}
						url = response.get("url", "")
						request_id = params.get("requestId")
						
						matches = (is_listings_query and "SearchResultsListingsGridQuery" in url) or (not is_listings_query and target_url in url)
						if request_id and matches and request_id not in seen_request_ids:
							seen_request_ids.add(request_id)
							logger.info(f"⚡ Detected new request: {url}")
							# Wait for response to complete
							time.sleep(1)
							try:
								body_resp = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
								encoded = body_resp.get("body", "")
								base64_encoded = body_resp.get("base64Encoded", False)
								if base64_encoded:
									decoded = base64.b64decode(encoded).decode(errors="replace")
								else:
									decoded = encoded
								all_responses.append(decoded)
								last_response_time = time.time()
								logger.info(f"📦 Captured response #{len(all_responses)} ({len(decoded)} bytes)")
								return True
							except Exception as e:
								logger.error(f"❌ Failed to capture response: {str(e)}")
					except Exception:
						continue
			except Exception:
				pass
				
			# Check in-page capture
			try:
				results = driver.execute_script("return window.__capturedResponses || [];")
				for entry in results:
					url = entry.get("url") if isinstance(entry, dict) else None
					if url:
						matches = (is_listings_query and "SearchResultsListingsGridQuery" in url) or (not is_listings_query and target_url in url)
						if matches:
							body = entry.get("body") if isinstance(entry, dict) else None
							if body and body not in all_responses:
								all_responses.append(body)
								last_response_time = time.time()
								logger.info(f"📦 Captured in-page response #{len(all_responses)} ({len(body)} bytes)")
								return True
			except Exception:
				pass
				
			if not wait_for_response or time.time() > deadline:
				break
				
			time.sleep(0.5)
		
		return False
	
	# Check for any responses from initial page load
	check_for_response(True)
	
	while True:
		# Scroll down by step_pixels
		driver.execute_script(f"window.scrollBy(0, {step_pixels});")
		logger.debug(f"📜 Scrolled {step_pixels}px")
		
		# First wait for scroll delay
		time.sleep(scroll_delay)
		
		# Check for and wait for any new responses
		if check_for_response():
			# If we found a response, wait until it's fully captured
			check_for_response(True)
		
		# Calculate new scroll height and compare with last scroll height
		new_height = driver.execute_script("return document.body.scrollHeight")
		current_pos = driver.execute_script("return window.pageYOffset;")
		
		# Check if we've been at the same position without new responses for too long
		if time.time() - last_response_time > response_timeout * 2:
			logger.info("⏱️ No new responses detected for a while, continuing...")
			last_response_time = time.time()  # Reset timer
		
		# Stop if we've reached the bottom (no height change and near bottom)
		if new_height == last_height and current_pos + driver.get_window_size()['height'] >= new_height - 200:
			# One final scroll to trigger any remaining loads
			driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
			time.sleep(scroll_delay * 2)
			# Give any final responses a chance to come in
			check_for_response(True)
			break
			
		last_height = new_height
	
	# Return all captured responses
	return all_responses


def send_to_api(data: dict) -> bool:
	"""Send normalized car data to the CarGenie API.
	
	Args:
		data: Normalized car data dictionary
		
	Returns:
		True if successful, False otherwise
	"""
	# Allow overriding target API via environment variable TARGET_API
	url = TARGET_API

	try:
		# Generate timestamp and signature
		timestamp = int(time.time())
		signature = generate_signature(timestamp)

		headers = {
			'AutoTrader-Signature': signature,
			'Content-Type': 'application/json'
		}

		# Make the API request
		response = requests.put(url, headers=headers, json=data)

		# Check if request was successful
		if response.status_code in [200, 201]:
			logger.info(f"✅ Successfully sent data to API for vehicle {data.get('id')}")
			return True
		else:
			logger.error(f"❌ API request failed with status {response.status_code}: {response.text}")
			return False

	except Exception as e:
		logger.error(f"❌ Failed to send data to API: {str(e)}")
		return False

def capture_product_data(driver: webdriver.Chrome, car_url: str) -> tuple[Optional[dict], Optional[dict]]:
	"""Visit a car detail page and capture both product-page and FPA data responses.

	Args:
		driver: Active Chrome WebDriver with performance logging enabled
		car_url: The URL of the car detail page to visit

	Returns:
		Tuple of (product_data, fpa_data) where each is either a parsed JSON dict
		or None if that response wasn't captured
	"""
	product_pattern = "product-page/v1/advert/"
	fpa_pattern = "opname=FPADataQuery"
	product_data = None
	fpa_data = None

	# Clear existing logs before navigating
	try:
		_ = driver.get_log("performance")
	except Exception:
		pass

	# Inject response capture hook
	inject_inpage_capture_hook(driver)
	logger.info(f"🔍 Visiting {car_url}")
	
	# Visit the page
	driver.get(car_url)
	time.sleep(2)  # Allow initial page load

	# Monitor both CDP and in-page capture for responses
	deadline = time.time() + 30  # 30 second timeout
	seen_request_ids = set()

	while time.time() < deadline and (product_data is None or fpa_data is None):
		# Check CDP logs
		try:
			logs = driver.get_log("performance")
			for entry in logs:
				try:
					message = json.loads(entry.get("message", "{}"))
					msg = message.get("message") or {}
					method = msg.get("method")
					params = msg.get("params") or {}

					if method != "Network.responseReceived":
						continue

					response = params.get("response") or {}
					url = response.get("url", "")
					request_id = params.get("requestId")

					if not request_id or request_id in seen_request_ids:
						continue

					# Check for product page data
					if product_pattern in url and not product_data:
						seen_request_ids.add(request_id)
						try:
							try:
								body_resp = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
								encoded = body_resp.get("body", "")
								base64_encoded = body_resp.get("base64Encoded", False)
								if base64_encoded:
									decoded = base64.b64decode(encoded).decode(errors="replace")
								else:
									decoded = encoded
								product_data = json.loads(decoded)
								logger.info(f"📦 Captured product data ({len(decoded)} bytes)")
							except Exception as e:
								logger.warning(f"⚠️ CDP capture failed, falling back to in-page capture: {str(e)}")
						except Exception as e:
							logger.error(f"❌ Failed to capture product data: {str(e)}")

					# Check for FPA data
					elif fpa_pattern in url and not fpa_data:
						seen_request_ids.add(request_id)
						try:
							body_resp = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
							encoded = body_resp.get("body", "")
							base64_encoded = body_resp.get("base64Encoded", False)
							if base64_encoded:
								decoded = base64.b64decode(encoded).decode(errors="replace")
							else:
								decoded = encoded
							fpa_data = json.loads(decoded)
							logger.info(f"📦 Captured FPA data ({len(decoded)} bytes)")
						except Exception as e:
							logger.error(f"❌ Failed to capture FPA data: {str(e)}")

				except Exception:
					continue
		except Exception:
			pass

		# Check in-page capture
		try:
			results = driver.execute_script("return window.__capturedResponses || [];")
			for entry in results:
				url = entry.get("url") if isinstance(entry, dict) else None
				if not url:
					continue

				body = entry.get("body") if isinstance(entry, dict) else None
				if not body:
					continue

				try:
					parsed = json.loads(body)
					if product_pattern in url and not product_data:
						product_data = parsed
						logger.info(f"📦 Captured product data from in-page ({len(body)} bytes)")
					elif fpa_pattern in url and not fpa_data:
						fpa_data = parsed
						logger.info(f"📦 Captured FPA data from in-page ({len(body)} bytes)")
				except Exception:
					pass
		except Exception:
			pass

		# Sleep briefly between checks
		time.sleep(0.5)

	return product_data, fpa_data

def log_autotrader_response(driver: webdriver.Chrome, target_url: str, timeout: int = 30, poll_interval: float = 1.0) -> Optional[str]:
	"""Listen for network responses and return the response body for target_url.

	This function polls Chrome performance logs (requires `enable_performance_logging=True`
	when creating the driver) and looks for `Network.responseReceived` events whose
	response.url matches `target_url`. When found it calls the CDP `Network.getResponseBody`
	to retrieve the body and returns it as a decoded string.

	Args:
		driver: Active Chrome WebDriver with performance logging enabled.
		target_url: The exact URL (or substring) to match against response URLs.
		timeout: Seconds to wait for the request to appear.
		poll_interval: Seconds between checking the performance log.

	Returns:
		The response body as a string if found, else None.
	"""

	# Ensure the Network domain is enabled in CDP so getResponseBody works
	try:
		driver.execute_cdp_cmd("Network.enable", {})
	except Exception:
		# Not fatal; we may still be able to call getResponseBody
		logger.debug("CDP Network.enable failed or not available")

	deadline = time.time() + timeout
	seen_request_ids = set()

	# Clear existing perf logs if any
	try:
		_ = driver.get_log("performance")
	except Exception:
		# If performance logs not available, return
		logger.error("Performance logs are not available on this driver. Create the driver with enable_performance_logging=True.")
		return None




	pattern = re.compile(re.escape(target_url))

	while time.time() < deadline:
		try:
			logs = driver.get_log("performance")
		except Exception as exc:
			logger.exception("Failed to fetch performance logs: %s", exc)
			time.sleep(poll_interval)
			continue

		for entry in logs:
			try:
				message = json.loads(entry.get("message", "{}"))
			except Exception:
				continue

			# message has structure: { "message": { "method": "Network.responseReceived", "params": { ... } } }
			msg = message.get("message") or {}
			method = msg.get("method")
			params = msg.get("params") or {}

			if method != "Network.responseReceived":
				continue

			response = params.get("response") or {}
			url = response.get("url", "")
			request_id = params.get("requestId")

			if not request_id or request_id in seen_request_ids:
				continue

			# Match either exact or substring depending on how target_url is provided
			if pattern.search(url):
				logger.info("Found matching response for URL: %s (requestId=%s)", url, request_id)
				seen_request_ids.add(request_id)
				# Retrieve body via CDP
				try:
					body_resp = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
					encoded = body_resp.get("body", "")
					base64_encoded = body_resp.get("base64Encoded", False)
					if base64_encoded:
						decoded = base64.b64decode(encoded).decode(errors="replace")
					else:
						decoded = encoded
					logger.info("Response body length=%d", len(decoded))
					# Optionally log the whole body (careful with large payloads)
					logger.debug("Response body: %s", decoded)
					return decoded
				except Exception as exc:
					logger.exception("Failed to get response body for %s: %s", request_id, exc)
					return None

		time.sleep(poll_interval)

	logger.warning("Timed out waiting for response matching: %s", target_url)
	return None


from datetime import datetime, timezone
import os

def normalize_car_data(product_data: dict, fpa_data: list) -> dict:
	"""Combine and normalize data into the target structure.
	
	Args:
		product_data: JSON response from product-page endpoint, which should contain
			contactDetails with vehicle information
		fpa_data: JSON response from FPA endpoint (list of responses)
		
	Returns:
		Dictionary containing normalized and combined car data in target format.
		The data will be saved to data/vehicles/{id}.json if successful.
	"""
	if not isinstance(product_data, dict):
		logger.error("Invalid product_data type")
		return None
	
	# FPA data should be a list but could be empty
	if fpa_data is not None and not isinstance(fpa_data, list):
		logger.error("Invalid fpa_data type")
		return None

	# Use timezone-aware UTC datetime to avoid deprecation warning
	current_time = datetime.now(timezone.utc).isoformat()
	
	def generate_image_id(url: str) -> str:
		"""Generate a unique image ID from the URL.
		
		Args:
			url: The image URL
			
		Returns:
			A 32-character hex string unique to this image URL
		"""
		# Get last part of URL as base for uniqueness
		path = url.split("/")[-1]
		# Generate a hash using random but consistent elements
		random.seed(path)  # Seed with URL to get consistent results
		hex_chars = string.hexdigits[:-6]  # a-f0-9 
		image_id = ''.join(random.choices(hex_chars, k=32))
		return image_id
	
	# Initialize target structure
	# Build the base structure with advertiser info from contact details
	contact_details = product_data.get("contactDetails", {})
	advertiser_info = {
		"advertiserId": contact_details.get("advertiserId"),
		"name": contact_details.get("advertiserName"),
		"email": contact_details.get("email"),
		"phone": contact_details.get("phoneNumberOne"),
		"website": contact_details.get("website"),
		"address": {
			"line1": contact_details.get("advertiserAddressOne"),
			"town": contact_details.get("advertiserTown"),
			"county": contact_details.get("advertiserCounty"),
			"postcode": contact_details.get("advertiserPostcode"),
		},
		"rating": {
			"overall": contact_details.get("overallReviewRating"),
			"count": contact_details.get("numberOfReviews"),
		},
		"coordinates": contact_details.get("coordinates", {}),
	}
	
	normalized = {
		"id": None,
		"time": current_time,
		"type": "STOCK_UPDATE",
		"clientId": advertiser_info["advertiserId"], # Set from contact details
		"stockEventSource": "AT_CONNECT",
		"target_api": TARGET_API,
		"username": advertiser_info["name"], # Set from contact details
		"data": {
			"vehicle": {
				"ownershipCondition": None,
				"registration": None,
				"vin": None,
				"engineNumber": None,
				"make": None,
				"model": None,
				"generation": None,
				"derivative": None,
				"derivativeId": None,
				"vehicleType": "Car",
				"trim": None,
				"bodyType": None,
				"fuelType": None,
				"cabType": None,
				"transmissionType": None,
				"wheelbaseType": None,
				"roofHeightType": None,
				"drivetrain": None,
				"seats": None,
				"doors": None,
				"cylinders": None,
				"valves": None,
				"engineTorqueNM": None,
				"co2EmissionGPKM": None,
				"topSpeedMPH": None,
				"zeroToSixtyMPHSeconds": None,
				"zeroToOneHundredKMPHSeconds": None,
				"badgeEngineSizeLitres": None,
				"badgeEngineSizeCC": None,
				"engineCapacityCC": None,
				"enginePowerBHP": None,
				"enginePowerPS": None,
				"fuelCapacityLitres": None,
				"emissionClass": None,
				"owners": None,
				"yearOfManufacture": None,
				"fuelEconomyNEDCExtraUrbanMPG": None,
				"fuelEconomyNEDCUrbanMPG": None,
				"fuelEconomyNEDCCombinedMPG": None,
				"fuelEconomyWLTPLowMPG": None,
				"fuelEconomyWLTPMediumMPG": None,
				"fuelEconomyWLTPHighMPG": None,
				"fuelEconomyWLTPExtraHighMPG": None,
				"fuelEconomyWLTPCombinedMPG": None,
				"bootSpaceSeatsUpLitres": None,
				"bootSpaceSeatsDownLitres": None,
				"insuranceGroup": None,
				"insuranceSecurityCode": None,
				"firstRegistrationDate": None,
				"colour": None,
				"style": None,
				"subStyle": None,
				"lengthMM": None,
				"heightMM": None,
				"widthMM": None,
				"wheelbaseMM": None,
				"payloadLengthMM": None,
				"payloadWidthMM": None,
				"payloadHeightMM": None,
				"payloadWeightKG": None,
				"minimumKerbWeightKG": None,
				"grossVehicleWeightKG": None,
				"batteryRangeMiles": None,
				"batteryCapacityKWH": None,
				"batteryUsableCapacityKWH": None,
				"fuelDelivery": None,
				"gears": None,
				"startStop": None,
				"engineTorqueLBFT": None,
				"grossCombinedWeightKG": None,
				"grossTrainWeightKG": None,
				"boreMM": None,
				"strokeMM": None,
				"cylinderArrangement": None,
				"engineMake": None,
				"valveGear": None,
				"axles": None,
				"countryOfOrigin": None,
				"driveType": None,
				"payloadVolumeCubicMetres": None,
				"rde2Compliant": None,
				"vehicleExciseDutyWithoutSupplementGBP": None,
				"sector": None,
				"lastServiceOdometerReadingMiles": None,
				"oem": {
					"make": None,
					"model": None,
					"derivative": None,
					"bodyType": None,
					"transmissionType": None,
					"drivetrain": None,
					"wheelbaseType": None,
					"roofHeightType": None,
					"engineType": None,
					"engineTechnology": None,
					"engineMarketing": None,
					"editionDescription": None,
					"colour": None
				},
				"manufacturerWarrantyCorrosionDurationYears": None,
				"manufacturerWarrantyPaintworkDurationYears": None,
				"manufacturerWarrantyStandardDurationYears": None,
				"manufacturerWarrantyStandardDistanceMiles": None,
				"manufacturerWarrantyBatteryDurationYears": None,
				"manufacturerWarrantyBatteryDistanceMiles": None
			},
			"advertiser": {
				"advertiserId": None,
				"name": None,
				"segment": None,
				"website": None,
				"phone": None,
				"location": {
					"addressLineOne": None,
					"town": None,
					"county": None,
					"region": None,
					"postCode": None,
					"latitude": None,
					"longitude": None
				},
				"advertStrapline": None
			},
			"adverts": {
				"forecourtPrice": {
					"amountGBP": None
				},
				"soldPrice": {
					"amountGBP": None
				},
				"forecourtPriceVatStatus": None,
				"vatScheme": None,
				"dueDate": None,
				"manufacturerApproved": False,
				"twelveMonthsMot": False,
				"motInsurance": None,
				"reservationStatus": None,
				"reservationDealId": None,
				"buyerPostcode": None,
				"retailAdverts": {
					"priceOnApplication": False,
					"suppliedPrice": {
						"amountGBP": None,
						"amountGBX": None
					},
					"totalPrice": {
						"amountGBP": None
					},
					"adminFee": {
						"amountGBP": None
					},
					"adminFeeOverride": {
						"amountGBP": None
					},
					"manufacturerRRP": {
						"amountGBP": None
					},
					"vatStatus": None,
					"attentionGrabber": None,
					"description": None,
					"description2": None,
					"priceIndicatorRating": None,
					"autotraderAdvert": {
						"status": "PUBLISHED"
					},
					"advertiserAdvert": {
						"status": "PUBLISHED"
					},
					"locatorAdvert": {
						"status": "NOT_PUBLISHED"
					},
					"exportAdvert": {
						"status": "NOT_PUBLISHED"
					},
					"profileAdvert": {
						"status": "NOT_PUBLISHED"
					},
					"displayOptions": {
						"excludePreviousOwners": False,
						"excludeStrapline": False,
						"excludeMot": False,
						"excludeWarranty": False,
						"excludeInteriorDetails": False,
						"excludeTyreCondition": False,
						"excludeBodyCondition": False
					}
				},
				"tradeAdverts": {
					"dealerAuctionAdvert": {
						"status": "NOT_PUBLISHED"
					}
				}
			},
			"metadata": {
				"stockId": None,
				"searchId": None,
				"externalStockId": None,
				"externalStockReference": None,
				"lastUpdated": None,
				"lastUpdatedByAdvertiser": None,
				"versionNumber": 1,
				"lifecycleState": "FORECOURT",
				"dateOnForecourt": None
			},
			"features": [],
			"highlights": [],
			"media": {
				"images": [],
				"video": {
					"href": None
				},
				"spin": {
					"href": None
				}
			},
			"history": {
				"scrapped": False,
				"stolen": False,
				"imported": False,
				"exported": False,
				"previousOwners": None
			},
			"check": {
				"insuranceWriteoffCategory": None,
				"scrapped": False,
				"stolen": False,
				"imported": False,
				"exported": False,
				"privateFinance": False,
				"tradeFinance": False,
				"highRisk": False,
				"mileageDiscrepancy": False,
				"colourChanged": False,
				"registrationChanged": False,
				"previousOwners": None
			}
		}
	}
	
	try:
		# First, prefer canonical vehicle fields from the FPA response if present
		vehicle = normalized["data"]["vehicle"]
		fpa_advert = None
		if isinstance(fpa_data, list) and len(fpa_data) > 0:
			fpa_resp = fpa_data[0]
			if isinstance(fpa_resp, dict):
				search_obj = fpa_resp.get("data", {}).get("search", {})
				fpa_advert = search_obj.get("advert") or search_obj.get("ad")
				if not isinstance(fpa_advert, dict):
					fpa_advert = None
				else:
					# Map id from FPA advert
					if fpa_advert.get("id"):
						normalized["id"] = fpa_advert.get("id")
					# Map registration
					reg = fpa_advert.get("registration")
					if reg:
						vehicle["registration"] = reg
					# Map generation: support both 'genaration' (typo) and 'generation'
					gen_obj = fpa_advert.get("genaration") or fpa_advert.get("generation")
					if isinstance(gen_obj, dict):
						vehicle["generation"] = gen_obj.get("name")
					elif isinstance(gen_obj, str):
						vehicle["generation"] = gen_obj
					# Map ownershipCondition from condition
					condition = fpa_advert.get("condition")
					if condition:
						vehicle["ownershipCondition"] = condition

					# Map trim and derivativeId from specification
					spec_obj = fpa_advert.get("specification") or fpa_advert.get("specifications")
					if isinstance(spec_obj, dict):
						# Map trim
						trim_val = spec_obj.get("trim")
						if isinstance(trim_val, dict):
							vehicle["trim"] = trim_val.get("name") or trim_val.get("value")
						else:
							vehicle["trim"] = trim_val
							
						# Map derivativeId
						derivative_id = spec_obj.get("derivativeId")
						if derivative_id:
							vehicle["derivativeId"] = derivative_id
				logger.info("Mapped vehicle fields from FPA advert")

		# Next, fall back to product_data parsing but do not overwrite FPA-provided fields
		if isinstance(product_data, dict):
			# Vehicle data from product response
			heading = product_data.get("heading", {})
			key_spec = product_data.get("keySpecification", [])
			specs = product_data.get("specs", [])
			contact_details = product_data.get("contactDetails", {})
			search_details = contact_details.get("search", {})
			advert = search_details.get("advert", {})
			specification = advert.get("specification", {})
			
			# Set vehicle data from contact details and search/advert data
			vehicle.setdefault("ownershipCondition", advert.get("condition") or "Used")
			vehicle["derivativeId"] = specification.get("derivativeId")
			
			# Only set other fields if not mapped from FPA
			if not vehicle.get("registration"):
				vehicle["registration"] = advert.get("registration") or next((spec["value"] for spec in key_spec if spec.get("label") == "Registration"), None)
			if not vehicle.get("make"):
				vehicle["make"] = advert.get("make") or heading.get("title", "").split()[0] if heading.get("title") else None
			if not vehicle.get("model"):
				vehicle["model"] = advert.get("model") or " ".join(heading.get("title", "").split()[1:]) if heading.get("title") else None
			if not vehicle.get("derivative"):
				vehicle["derivative"] = advert.get("derivative") or heading.get("subTitle")
			if not vehicle.get("trim"):
				vehicle["trim"] = specification.get("trim") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Trim"), None)
			if not vehicle.get("bodyType"):
				vehicle["bodyType"] = specification.get("bodyType") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Body type"), None)
			if not vehicle.get("fuelType"):
				vehicle["fuelType"] = specification.get("fuelType") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Fuel type"), None)
			if not vehicle.get("transmissionType"):
				vehicle["transmissionType"] = specification.get("transmission") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Gearbox"), None)
			if not vehicle.get("doors"):
				vehicle["doors"] = specification.get("doors") or next((int(spec["value"]) for spec in key_spec if spec.get("label") == "Doors"), None)
			if not vehicle.get("seats"):
				vehicle["seats"] = specification.get("seats") or next((int(spec["value"]) for spec in key_spec if spec.get("label") == "Seats"), None)
			if not vehicle.get("colour"):
				vehicle["colour"] = specification.get("colour") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Body colour" and spec.get("specKey") == "BODYCOLOUR"), None)
			if not vehicle.get("emissionClass"):
				vehicle["emissionClass"] = specification.get("emissionClass") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Emission class"), None)
			if not vehicle.get("owners"):
				vehicle["owners"] = advert.get("previousOwners") or next((int(spec["value"]) for spec in key_spec if spec.get("label") == "Owners" and spec.get("specKey") == "OWNERS"), None)
			if not vehicle.get("engineNumber"):
				vehicle["engineNumber"] = specification.get("engineNumber") or next((spec.get("value") for spec in key_spec if spec.get("label") == "Engine number"), None)
			if not vehicle.get("vin"):
				vehicle["vin"] = specification.get("vin") or next((spec.get("value") for spec in key_spec if spec.get("label") == "VIN"), None)
			
			# Map all available key specifications
			for spec in key_spec:
				label = spec.get("label")
				value = spec.get("value")
				if not value:
					continue

				if label == "Drivetrain" and not vehicle.get("drivetrain"):
					vehicle["drivetrain"] = value
				elif label == "Cylinders" and not vehicle.get("cylinders"):
					try:
						vehicle["cylinders"] = int(value)
					except (ValueError, TypeError):
						pass
				elif label == "Valves" and not vehicle.get("valves"):
					try:
						vehicle["valves"] = int(value)
					except (ValueError, TypeError):
						pass
				elif label == "Gears" and not vehicle.get("gears"):
					try:
						vehicle["gears"] = int(value)
					except (ValueError, TypeError):
						pass
				elif label == "Engine capacity" and not vehicle.get("engineCapacityCC"):
					try:
						if "cc" in value.lower():
							vehicle["engineCapacityCC"] = int(value.lower().replace("cc", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Insurance group" and not vehicle.get("insuranceGroup"):
					vehicle["insuranceGroup"] = value
				elif label == "Length" and not vehicle.get("lengthMM"):
					try:
						if "mm" in value.lower():
							vehicle["lengthMM"] = int(value.lower().replace("mm", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Width" and not vehicle.get("widthMM"):
					try:
						if "mm" in value.lower():
							vehicle["widthMM"] = int(value.lower().replace("mm", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Height" and not vehicle.get("heightMM"):
					try:
						if "mm" in value.lower():
							vehicle["heightMM"] = int(value.lower().replace("mm", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Wheelbase" and not vehicle.get("wheelbaseMM"):
					try:
						if "mm" in value.lower():
							vehicle["wheelbaseMM"] = int(value.lower().replace("mm", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Minimum kerb weight" and not vehicle.get("minimumKerbWeightKG"):
					try:
						if "kg" in value.lower():
							vehicle["minimumKerbWeightKG"] = int(value.lower().replace("kg", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Boot space (seats up)" and not vehicle.get("bootSpaceSeatsUpLitres"):
					try:
						if "litres" in value.lower():
							vehicle["bootSpaceSeatsUpLitres"] = int(value.lower().replace("litres", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Boot space (seats down)" and not vehicle.get("bootSpaceSeatsDownLitres"):
					try:
						if "litres" in value.lower():
							vehicle["bootSpaceSeatsDownLitres"] = int(value.lower().replace("litres", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Fuel tank capacity" and not vehicle.get("fuelCapacityLitres"):
					try:
						if "litres" in value.lower():
							vehicle["fuelCapacityLitres"] = float(value.lower().replace("litres", "").strip())
					except (ValueError, TypeError):
						pass
				elif label == "Start/Stop" and not vehicle.get("startStop"):
					vehicle["startStop"] = value.lower() == "yes"

			# Performance and engine specs
			for spec_group in specs:
				if spec_group.get("category") in ["Performance", "Engine & Performance"]:
					for item in spec_group.get("items", []):
						name = item.get("name")
						value = item.get("value", "")
						if name == "Top speed" and not vehicle.get("topSpeedMPH"):
							vehicle["topSpeedMPH"] = int(value.replace("mph", "").strip()) if "mph" in value else None
						elif name == "0-62mph" and not vehicle.get("zeroToSixtyMPHSeconds"):
							vehicle["zeroToSixtyMPHSeconds"] = float(value.replace("seconds", "").strip()) if "seconds" in value else None
						elif name == "Engine power" and not vehicle.get("enginePowerBHP"):
							if "BHP" in value:
								vehicle["enginePowerBHP"] = int(value.replace("BHP", "").strip())
						elif name == "Engine torque" and not vehicle.get("engineTorqueNM"):
							if "NM" in value.upper():
								try:
									vehicle["engineTorqueNM"] = int(value.upper().replace("NM", "").strip())
								except (ValueError, TypeError):
									pass
							elif "LB FT" in value.upper() and not vehicle.get("engineTorqueLBFT"):
								try:
									vehicle["engineTorqueLBFT"] = float(value.upper().replace("LB FT", "").strip())
								except (ValueError, TypeError):
									pass
						elif name == "0-62mph" and not vehicle.get("zeroToOneHundredKMPHSeconds"):
							try:
								vehicle["zeroToOneHundredKMPHSeconds"] = float(value.replace("seconds", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Engine power" and not vehicle.get("enginePowerBHP"):
							try:
								if "BHP" in value.upper():
									vehicle["enginePowerBHP"] = int(value.upper().replace("BHP", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Top speed" and not vehicle.get("topSpeedMPH"):
							try:
								if "MPH" in value.upper():
									vehicle["topSpeedMPH"] = int(value.upper().replace("MPH", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Cylinders" and not vehicle.get("cylinders"):
							try:
								vehicle["cylinders"] = int(value)
							except (ValueError, TypeError):
								pass
						elif name == "Valves" and not vehicle.get("valves"):
							try:
								vehicle["valves"] = int(value)
							except (ValueError, TypeError):
								pass
						elif name == "Miles per gallon" and not vehicle.get("fuelEconomyNEDCCombinedMPG"):
							try:
								if "MPG" in value.upper():
									vehicle["fuelEconomyNEDCCombinedMPG"] = float(value.upper().replace("MPG", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Cylinder arrangement" and not vehicle.get("cylinderArrangement"):
							vehicle["cylinderArrangement"] = value
						elif name == "Engine make" and not vehicle.get("engineMake"):
							vehicle["engineMake"] = value
						elif name == "Valve gear" and not vehicle.get("valveGear"):
							vehicle["valveGear"] = value
						elif name == "Drive type" and not vehicle.get("driveType"):
							vehicle["driveType"] = value
						elif name == "Fuel delivery" and not vehicle.get("fuelDelivery"):
							vehicle["fuelDelivery"] = value
						elif name == "Bore" and not vehicle.get("boreMM"):
							try:
								if "mm" in value.lower():
									vehicle["boreMM"] = int(value.lower().replace("mm", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Stroke" and not vehicle.get("strokeMM"):
							try:
								if "mm" in value.lower():
									vehicle["strokeMM"] = int(value.lower().replace("mm", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Badge engine size" and not vehicle.get("badgeEngineSizeLitres"):
							try:
								if "L" in value.upper():
									vehicle["badgeEngineSizeLitres"] = float(value.upper().replace("L", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Gross vehicle weight" and not vehicle.get("grossVehicleWeightKG"):
							try:
								if "kg" in value.lower():
									vehicle["grossVehicleWeightKG"] = int(value.lower().replace("kg", "").strip())
							except (ValueError, TypeError):
								pass
						elif name == "Engine technology" and not vehicle["oem"].get("engineTechnology"):
							vehicle["oem"]["engineTechnology"] = value
						elif name == "Engine type" and not vehicle["oem"].get("engineType"):
							vehicle["oem"]["engineType"] = value
			
			# Map OEM data and additional specs
			for spec_group in specs:
				category = spec_group.get("category", "")
				
				# Engine and technology details
				if category == "Engine & Performance" or category == "Performance":
					for item in spec_group.get("items", []):
						name = item.get("name", "").strip()
						value = item.get("value", "").strip()
						
						if "Engine type" in name and not vehicle["oem"].get("engineType"):
							vehicle["oem"]["engineType"] = value
						elif "Engine technology" in name and not vehicle["oem"].get("engineTechnology"):
							vehicle["oem"]["engineTechnology"] = value
						elif "Engine marketing" in name and not vehicle["oem"].get("engineMarketing"):
							vehicle["oem"]["engineMarketing"] = value
							
				# Vehicle details
				elif category == "Vehicle":
					for item in spec_group.get("items", []):
						name = item.get("name", "").strip()
						value = item.get("value", "").strip()
						
						if not vehicle["oem"].get("make") and name == "Make":
							vehicle["oem"]["make"] = value
						elif not vehicle["oem"].get("model") and name == "Model":
							vehicle["oem"]["model"] = value
						elif not vehicle["oem"].get("bodyType") and name == "Body type":
							vehicle["oem"]["bodyType"] = value
						elif not vehicle["oem"].get("transmissionType") and name == "Transmission":
							vehicle["oem"]["transmissionType"] = value
						elif not vehicle["oem"].get("drivetrain") and name == "Drivetrain":
							vehicle["oem"]["drivetrain"] = value
						elif not vehicle["oem"].get("wheelbaseType") and name == "Wheelbase type":
							vehicle["oem"]["wheelbaseType"] = value
						elif not vehicle["oem"].get("roofHeightType") and name == "Roof height":
							vehicle["oem"]["roofHeightType"] = value
						elif not vehicle["oem"].get("editionDescription") and name == "Edition":
							vehicle["oem"]["editionDescription"] = value
						elif not vehicle["oem"].get("colour") and name == "Colour":
							vehicle["oem"]["colour"] = value
				
				# Country of origin and sector
				for item in spec_group.get("items", []):
					name = item.get("name")
					value = item.get("value")
					if name == "Country of origin" and not vehicle.get("countryOfOrigin"):
						vehicle["countryOfOrigin"] = value
					elif name == "Sector" and not vehicle.get("sector"):
						vehicle["sector"] = value
			
			# NEDC Fuel economy
			fuel_economy = next((g for g in specs if g.get("category") == "Fuel economy"), {})
			for item in fuel_economy.get("items", []):
				name = item.get("name", "")
				value = item.get("value", "")
				try:
					if "Extra urban" in name and not vehicle.get("fuelEconomyNEDCExtraUrbanMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyNEDCExtraUrbanMPG"] = float(value.lower().replace("mpg", "").strip())
					elif "Urban" in name and not vehicle.get("fuelEconomyNEDCUrbanMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyNEDCUrbanMPG"] = float(value.lower().replace("mpg", "").strip())
					elif "Combined" in name and not vehicle.get("fuelEconomyNEDCCombinedMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyNEDCCombinedMPG"] = float(value.lower().replace("mpg", "").strip())
				except (ValueError, TypeError):
					pass
			
			# WLTP Fuel economy
			wltp_economy = next((g for g in specs if g.get("category") == "WLTP fuel economy"), {})
			for item in wltp_economy.get("items", []):
				name = item.get("name", "")
				value = item.get("value", "")
				try:
					if "Low" in name and not vehicle.get("fuelEconomyWLTPLowMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyWLTPLowMPG"] = float(value.lower().replace("mpg", "").strip())
					elif "Medium" in name and not vehicle.get("fuelEconomyWLTPMediumMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyWLTPMediumMPG"] = float(value.lower().replace("mpg", "").strip())
					elif "High" in name and not vehicle.get("fuelEconomyWLTPHighMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyWLTPHighMPG"] = float(value.lower().replace("mpg", "").strip())
					elif "Extra High" in name and not vehicle.get("fuelEconomyWLTPExtraHighMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyWLTPExtraHighMPG"] = float(value.lower().replace("mpg", "").strip())
					elif "Combined" in name and not vehicle.get("fuelEconomyWLTPCombinedMPG"):
						if "mpg" in value.lower():
							vehicle["fuelEconomyWLTPCombinedMPG"] = float(value.lower().replace("mpg", "").strip())
				except (ValueError, TypeError):
					pass

			# Warranty information from specs
			warranty = next((g for g in specs if g.get("category") == "Warranty"), {})
			for item in warranty.get("items", []):
				name = item.get("name", "")
				value = item.get("value", "")
				try:
					if "Paint" in name and "years" in value.lower():
						vehicle["manufacturerWarrantyPaintworkDurationYears"] = int(value.lower().split("years")[0].strip())
					elif "Anti-perforation" in name and "years" in value.lower():
						vehicle["manufacturerWarrantyCorrosionDurationYears"] = int(value.lower().split("years")[0].strip())
					elif "Mechanical" in name:
						if "years" in value.lower():
							vehicle["manufacturerWarrantyStandardDurationYears"] = int(value.lower().split("years")[0].strip())
						if "miles" in value.lower():
							try:
								mileage = value.lower().split("miles")[0].strip()
								mileage = mileage.replace(",", "")
								vehicle["manufacturerWarrantyStandardDistanceMiles"] = int(mileage)
							except (ValueError, TypeError):
								pass
				except (ValueError, TypeError):
					pass
			
			# Map advertiser data from product_data's contactDetails
			contact_details = product_data.get("contactDetails", {})
			advertiser = normalized["data"]["advertiser"]
			if not advertiser.get("advertiserId"):
				advertiser.update({
					"advertiserId": contact_details.get("advertiserId"),
					"name": contact_details.get("advertiserName"),
					"website": contact_details.get("website"),
					"phone": contact_details.get("phoneNumberOne"),
					"advertStrapline": None  # Not present in contactDetails
				})
			advertiser["location"].update({
				"addressLineOne": contact_details.get("advertiserAddressOne"),
				"town": contact_details.get("advertiserTown"),
				"county": contact_details.get("advertiserCounty"),
				"postCode": contact_details.get("advertiserPostcode"),
				"latitude": contact_details.get("coordinates", {}).get("latitude"),
				"longitude": contact_details.get("coordinates", {}).get("longitude")
			})
			
			# Adverts and media from product_data if not provided by FPA
			heading = product_data.get("heading", {}) if isinstance(product_data, dict) else {}
			if not normalized["data"]["adverts"].get("forecourtPrice") or normalized["data"]["adverts"]["forecourtPrice"].get("amountGBP") is None:
				price = heading.get("priceBreakdown", {}).get("price", {})
				normalized["data"]["adverts"]["forecourtPrice"]["amountGBP"] = price.get("price")
				normalized["data"]["adverts"]["retailAdverts"].update({
					"priceOnApplication": False,
					"suppliedPrice": {
						"amountGBP": price.get("price"),
						"amountGBX": price.get("price") * 100 if price.get("price") else None
					},
					"totalPrice": {
						"amountGBP": price.get("price")
					},
					"attentionGrabber": product_data.get("overview", {}).get("attentionGrabber"),
					"description": product_data.get("description", {}).get("text", [""])[0] if isinstance(product_data.get("description", {}).get("text"), list) else None,
					# Prefer strapline from contactDetails (advertiser source of truth), fall back to legacy seller.strpaline
					"description2": contact_details.get("advertiserStrapline") or product_data.get("seller", {}).get("strapline")
				})
			
			# Features from featuresWithDisclaimer.features
			features_with_disclaimer = product_data.get("featuresWithDisclaimer", {})
			if features_with_disclaimer and features_with_disclaimer.get("features"):
				normalized["data"]["features"] = [
					{
						"name": feature.get("name"),
						"type": feature.get("type", "Standard"),
						"standardName": feature.get("name"),
						"category": feature.get("category"),
						"rarityRating": feature.get("rarityRating"),
						"valueRating": feature.get("valueRating")
					}
					for feature in features_with_disclaimer.get("features", [])
				]
			
			if product_data.get("highlights"):
				normalized["data"]["highlights"] = [
					{
						"name": highlight.get("text")
					}
					for highlight in product_data.get("highlights", [])
				]
			
			# History from product data
			history_data = product_data.get("history", {})
			if history_data:
				normalized["data"]["history"].update({
					"scrapped": history_data.get("scrapped", False),
					"stolen": history_data.get("stolen", False),
					"imported": history_data.get("imported", False),
					"exported": history_data.get("exported", False),
					"previousOwners": history_data.get("previousOwners")
				})
				
				# Also update check data which often mirrors history
				normalized["data"]["check"].update({
					"insuranceWriteoffCategory": history_data.get("writeOffCategory"),
					"scrapped": history_data.get("scrapped", False),
					"stolen": history_data.get("stolen", False),
					"imported": history_data.get("imported", False),
					"exported": history_data.get("exported", False),
					"privateFinance": history_data.get("privateFinance", False),
					"tradeFinance": history_data.get("tradeFinance", False),
					"highRisk": history_data.get("highRisk", False),
					"mileageDiscrepancy": history_data.get("mileageDiscrepancy", False),
					"colourChanged": history_data.get("colourChanged", False),
					"registrationChanged": history_data.get("registrationChanged", False),
					"previousOwners": history_data.get("previousOwners")
				})
			
			# Media
			gallery = product_data.get("gallery", {}) if isinstance(product_data, dict) else {}
			# Always process images to ensure IDs are generated
			images = []
			for img in gallery.get("images", []):
				url = img.get("url", "")
				if url:
					# Remove {resize} placeholder and generate image ID
					href = url.replace("{resize}", "")
					image_id = generate_image_id(href)
					
					images.append({
						"imageId": image_id,
						"href": href,
						"source": "FEED",
						"classificationTags": [
							{
								"label": tag.get("name"),
								"category": tag.get("category")
							}
							for tag in img.get("classificationTags", [])
						]
					})
			normalized["data"]["media"]["images"] = images
			
			# Map advertTrackingData
			tracking_data = product_data.get("advertTrackingData", {})
			if tracking_data:
				advert_context = tracking_data.get("advertContext", {})
				vehicle_context = tracking_data.get("vehicleContext", {})
				price_context = tracking_data.get("priceIndicatorContext", {})
				distance_context = tracking_data.get("distanceContext", {})

				# Map mileage and generate VIN if not already set
				if advert_context.get("mileage"):
					vehicle["lastServiceOdometerReadingMiles"] = advert_context["mileage"]
				if advert_context.get("year"):
					vehicle["yearOfManufacture"] = advert_context["year"]
				if not vehicle.get("vin"):
					vehicle["vin"] = generate_random_vin()

				# Update vehicle data from vehicleContext
				if vehicle_context:
					vehicle.update({
						"bodyType": vehicle_context.get("bodyType") if not vehicle.get("bodyType") else vehicle["bodyType"],
						"fuelType": vehicle_context.get("fuelType") if not vehicle.get("fuelType") else vehicle["fuelType"],
						"transmissionType": vehicle_context.get("transmission") if not vehicle.get("transmissionType") else vehicle["transmissionType"],
						"drivetrain": vehicle_context.get("standardDrivetrain") if not vehicle.get("drivetrain") else vehicle["drivetrain"],
						"engineCapacityCC": vehicle_context.get("standardEngineSizeCC") if not vehicle.get("engineCapacityCC") else vehicle["engineCapacityCC"],
						"badgeEngineSizeLitres": vehicle_context.get("standardEngineSizeLitres") if not vehicle.get("badgeEngineSizeLitres") else vehicle["badgeEngineSizeLitres"],
						"emissionClass": vehicle_context.get("emissionClass") if not vehicle.get("emissionClass") else vehicle["emissionClass"],
						"trim": vehicle_context.get("standardTrim") if not vehicle.get("trim") else vehicle["trim"],
						"wheelbaseType": vehicle_context.get("wheelbaseType") if not vehicle.get("wheelbaseType") else vehicle["wheelbaseType"],
						"colour": vehicle_context.get("colour") if not vehicle.get("colour") else vehicle["colour"]
					})

					# Update OEM data
					vehicle["oem"].update({
						"make": vehicle_context.get("standardMake"),
						"model": vehicle_context.get("standardModel"),
						"bodyType": vehicle_context.get("bodyType"),
						"transmissionType": vehicle_context.get("transmission"),
						"drivetrain": vehicle_context.get("standardDrivetrain"),
						"wheelbaseType": vehicle_context.get("wheelbaseType")
					})

				# Update metadata
				normalized["data"]["metadata"].update({
					"stockId": product_data.get("id"),
					"searchId": advert_context.get("advertId") or normalized.get("id"),
					"lastUpdated": product_data.get("lastUpdated"),
					"dateOnForecourt": product_data.get("dateOnForecourt")
				})

				# Update adverts section with tracking data
				normalized["data"]["adverts"].update({
					"manufacturerApproved": advert_context.get("advertiserType") == "manufacturer",
					"reservationStatus": advert_context.get("reservationEligibility"),
					"reservationDealId": None,  # Not in tracking data
					"buyerPostcode": None  # Set elsewhere if available
				})

				# Update retail adverts
				normalized["data"]["adverts"]["retailAdverts"].update({
					"priceIndicatorRating": price_context.get("ratingLabel", "").upper() if price_context else None
				})

				# Set digital retailing status if available
				if "digitalRetailingEnabled" in vehicle_context:
					normalized["data"]["adverts"]["retailAdverts"]["displayOptions"].update({
						"digitalRetailingEnabled": vehicle_context["digitalRetailingEnabled"]
					})
	
	except Exception as e:
		logger.error(f"❌ Error normalizing car data: {str(e)}")
		logger.debug("Product data type: %s", type(product_data))
		logger.debug("FPA data type: %s", type(fpa_data))
		if isinstance(fpa_data, list):
			logger.debug("FPA data length: %d", len(fpa_data))
		
	return normalized

if __name__ == "__main__":
	# Quick sanity-run example. This will attempt to download chromedriver if
	# webdriver-manager is available and then visit Autotrader and attempt to
	# intercept the specific network response.
	logging.basicConfig(level=logging.INFO)
	target = (
		"https://www.autotrader.co.uk/at-gateway?opname=SearchResultsListingsGridQuery&"
		"opname=SearchResultsFacetsWithGroupsQuery"
	)

	try:
		# Enable performance logging so we can inspect network events
		d = connect_chrome_driver(headless=False, enable_performance_logging=True)
		# Enable Network domain before navigation so response bodies are available
		try:
			d.execute_cdp_cmd("Network.enable", {})
		except Exception:
			logger.debug("Could not enable Network CDP domain before navigation")

		# First phase: Get all car links
		logger.info("🔍 Starting request monitoring")
		
		# Dealer listing URL comes from environment (DEALER_LISTING_URL) so it's configurable
		d.get(DEALER_LISTING_URL)
		logger.info(f"🌐 Page loaded: {d.title}")

		# Give initial page load time to complete and trigger first request
		time.sleep(3)
		logger.info("📜 Starting scroll and capture...")
		responses = scroll_to_bottom(d, target, scroll_delay=0.5, step_pixels=300)
		logger.info("✅ Reached bottom of page")
		
		if not responses:
			logger.info("↪️ Falling back to in-page capture")
			body = capture_response_via_inpage(d, target, timeout=20)
			if body:
				responses = [body]

		car_data = []
		all_links = set()
		if responses:
			try:
				from extract_links import extract_fpa_links
				
				# Process each response to get links
				limit_reached = False
				for i, response in enumerate(responses, 1):
					try:
						parsed = json.loads(response)
						filename = os.path.join("data", f"autotrader_response_{i}.json")
						try:
							with open(filename, "w", encoding="utf-8") as f:
								json.dump(parsed, f, indent=2, ensure_ascii=False)
							logger.info(f"💾 Saved response to {filename}")
						except Exception as save_error:
							logger.error(f"❌ Failed to save response: {str(save_error)}")
						
						# Extract and collect unique links
						links = extract_fpa_links(filename)
						prev_count = len(all_links)
						if LIMIT is None:
							# No limit: add all links at once
							all_links.update(links)
						else:
							# Add links one-by-one and stop immediately when LIMIT reached
							for link in links:
								if len(all_links) >= LIMIT:
									break
								all_links.add(link)
						new_links = len(all_links) - prev_count
						logger.info(f"📄 Response #{i}: {len(links)} links ({new_links} new)")
						# If LIMIT is set and we've reached it, stop processing further responses
						if LIMIT is not None and len(all_links) >= LIMIT:
							logger.info(f"🔢 Reached LIMIT={LIMIT}; stopping collection of listings")
							limit_reached = True
							break
					except Exception as e:
						logger.error(f"❌ Failed to process response #{i}: {str(e)}")
				
				# Second phase: Visit each car page and collect detailed data
				# Respect LIMIT when processing links
				logger.info(f"🚗 Found {len(all_links)} cars to process")
				links_to_process = list(all_links)
				if LIMIT is not None:
					links_to_process = links_to_process[:LIMIT]
				for i, link in enumerate(links_to_process, 1):
					try:
						logger.info(f"� Processing car {i}/{len(all_links)}")
						product_data, fpa_data = capture_product_data(d, link)
						
						if product_data or fpa_data:
							# Normalize and combine the data
							normalized = normalize_car_data(product_data, fpa_data)
							if normalized:
								# Save vehicle data to file and only send to API if not already recorded
								try:
									vehicle_id = normalized.get('id')
									if vehicle_id:
										vehicle_file = os.path.join("data", "vehicles", f"{vehicle_id}.json")
										# If file exists, skip sending to avoid duplicates
										if os.path.exists(vehicle_file):
											logger.info(f"⏭️ Vehicle {vehicle_id} already recorded at {vehicle_file}; skipping API send")
										else:
											# Save the file and send
											with open(vehicle_file, "w", encoding="utf-8") as f:
												json.dump(normalized, f, indent=2, ensure_ascii=False)
												logger.info(f"💾 Saved vehicle data to {vehicle_file}")
												# Send data to API
												if send_to_api(normalized):
													logger.info(f"✅ Successfully processed car {vehicle_id}")
												else:
													logger.error(f"❌ Failed to send car {vehicle_id} to API")
									else:
										# No vehicle id: save to a temp file (with index) and still send because we can't dedupe
										tmp_file = os.path.join("data", "vehicles", f"no-id-{int(time.time())}-{random.randint(1000,9999)}.json")
										with open(tmp_file, "w", encoding="utf-8") as f:
											json.dump(normalized, f, indent=2, ensure_ascii=False)
										logger.warning(f"⚠️ Vehicle had no id; saved to {tmp_file} and sending to API (cannot dedupe)")
										if send_to_api(normalized):
											logger.info(f"✅ Successfully processed car (no id) {i}")
										else:
											logger.error(f"❌ Failed to send car (no id) {i} to API")
								except Exception as save_error:
									logger.error(f"❌ Failed to save or send vehicle data: {str(save_error)}")
							else:
								logger.warning(f"⚠️ Failed to normalize data for {link}")
						else:
							logger.warning(f"⚠️ No data captured for {link}")
						
						# Brief pause between requests
						time.sleep(2)
						
					except Exception as e:
						logger.error(f"❌ Failed to process car {i}: {str(e)}")
						continue
				
				# Count files in vehicles directory
				vehicle_files = len([f for f in os.listdir(os.path.join("data", "vehicles")) if f.endswith('.json')])
				logger.info(f"🎉 Completed! Processed and saved {vehicle_files} cars successfully")
				
			except Exception as e:
				logger.error(f"❌ Failed to process responses: {str(e)}")
		else:
			logger.error("❌ No initial responses captured")

	except Exception as exc:
		logger.exception("Failed to start Chrome driver or capture response: %s", exc)
	finally:
		try:
			d.quit()
		except Exception:
			pass

