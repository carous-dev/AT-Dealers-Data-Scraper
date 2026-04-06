# Parses dealer info from AutoTrader listings
import logging
import json
import os
import asyncio
import pandas as pd
from pyppeteer.page import Page
import re
from typing import Dict, List, Any, Tuple, Optional, cast

# === Logging configuration with colors ===
class ColoredFormatter(logging.Formatter):
    COLORS = {
        'INFO': '\033[97m',     # White
        'WARNING': '\033[93m',  # Yellow
        'ERROR': '\033[91m',    # Red
        'RESET': '\033[0m'
    }

    def format(self, record):
        color = self.COLORS.get(record.levelname, self.COLORS['RESET'])
        message = super().format(record)
        return f"{color}{message}{self.COLORS['RESET']}"

handler = logging.StreamHandler()
formatter = ColoredFormatter('[%(levelname)s] %(message)s')
handler.setFormatter(formatter)
logging.basicConfig(level=logging.INFO, handlers=[handler])

PROGRESS_FILE = "progress.json"

# Check if progress file exists, if not create it
if not os.path.exists(PROGRESS_FILE):
    with open(PROGRESS_FILE, 'w') as f:
        json.dump({"last_page": 1, "item_nu": 1}, f)

# Load progress from file
def load_progress():
    if not os.path.exists(PROGRESS_FILE):
        return 1, 1  # Default start page and item number
    with open(PROGRESS_FILE, "r") as f:
        progress = json.load(f)
        return progress.get("last_code_nu"), progress.get("last_page", 1), progress.get("item_nu", 1)

# Save progress to file
def save_progress(progress):
    last_code_nu = progress.get("last_code_nu", 1)
    page = progress.get("last_page", 1)
    item_nu = progress.get("item_nu", 1)
    with open(PROGRESS_FILE, "w") as f:
        json.dump({"last_code_nu": last_code_nu, "last_page": page, "item_nu": item_nu}, f)

# Save dealer info to CSV
def save_to_csv(dealer, filename="output/dealers.csv"):
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    if dealer:
        normalized_dealer = {
            "Name": dealer.get("name", ""),
            "Address": " ".join(dealer.get("address", "").splitlines()).replace(",", ""),
            "Phone": ", ".join(dealer.get("phone", [])),
            "Emails": ", ".join(dealer.get("emails", [])),
            "Website": dealer.get("website", ""),
            "Powered by": dealer.get("powered_by", ""),
            "Rating": dealer.get("rating", ""),
            "Total_cars": dealer.get("total_cars", 0),
            "Autotrader Profile": dealer.get("autotrader_profile", "")
        }

        df = pd.DataFrame([normalized_dealer])

        # Check if file exists and is non-empty
        header = not (os.path.isfile(filename) and os.path.getsize(filename) > 0)

        df.to_csv(filename, index=False, mode='a',
                  header=header,
                  columns=["Name", "Address", "Phone", "Emails", "Website", "Powered by",
                           "Rating", "Total_cars", "Autotrader Profile"])
        
def is_cloudflare_challenge(driver):
    try:
        body_text = driver.find_element(By.TAG_NAME, "body").text
        title = driver.title.lower()
        if "verify you are human" in body_text.lower():
            return True
        if "just a moment" in title or "checking your browser" in title:
            return True
        challenge_elements = driver.find_elements(By.CSS_SELECTOR, "#cf-challenge-running, div[class*='challenge']")
        if challenge_elements:
            return True
    except Exception:
        pass
    return False

async def extract_dealer_info(page: Page, postcodes: List[str]):
    for index, postcode in enumerate(postcodes):
        last_code_nu, last_page, item_nu = load_progress()
        postcode = postcodes[last_code_nu - 1] if last_code_nu else postcode

        start_page = f"https://www.autotrader.co.uk/cars/dealers/search?sort=with-retailer-reviews&advertising-locations=at_cars&forSale=on&toOrder=on&radius=1501&make=&model=&postcode={postcode}"

        await page.goto(start_page, {'waitUntil': 'networkidle0'})
        
        if await is_cloudflare_challenge(page):
            logging.warning("Cloudflare challenge detected. Please solve it in the browser.")
            print("\033[92mIf CAPTCHA is visible, please solve it in browser.\033[0m")
            input("\033[92mPress Enter after solving the CAPTCHA manually...\033[0m")
            await asyncio.sleep(5)

        await page.waitForSelector('#content')
        await asyncio.sleep(6)

        pagination_text = await page.evaluate('() => document.querySelector("#content > div > article > div:nth-child(2) > div:nth-child(1) > div:nth-child(1) > p").innerText')
        total_pages = int(pagination_text.split()[-1].replace(',', '')) + 1

        last_code_nu, last_page, item_nu = load_progress()
        if last_page > total_pages:
            logging.warning(f"Last page {last_page} exceeds total pages {total_pages}. Resetting to 1.")
            last_page = 1

        for page_num in range(last_page, total_pages + 1):
            logging.info(f"Scraping page {page_num} of {total_pages}")
            await page.goto(f"{start_page}&page={page_num}", {'waitUntil': 'networkidle0'})
            await page.waitForSelector('#content')
            await asyncio.sleep(6)

            dealer_urls = await page.evaluate('''() => {
                const links = document.querySelectorAll('#content > div > article > div:nth-child(2) > ul > li > div > header > h3 > a');
                return Array.from(links, link => link.href);
            }''')
            logging.info(f"Found {len(dealer_urls)} dealers on page {page_num}")

            if not dealer_urls:
                logging.warning(f"No dealer found on page {page_num}. Exiting.")
                save_progress({"last_code_nu": index, "last_page": 1, "item_nu": 1})
                return

            for url_index in range(item_nu - 1, len(dealer_urls)):
                try:
                    dealer_url = dealer_urls[url_index]
                    dealer_info = await scrape_dealer_info(page, dealer_url)
                    if dealer_info:
                        save_to_csv(dealer_info)
                    item_nu = url_index + 1
                    save_progress({"last_page": page_num, "item_nu": item_nu})
                    await asyncio.sleep(10)
                except Exception as e:
                    logging.error(f"Error extracting dealer info: {e}")
                    continue

            item_nu = 1
            save_progress({"last_page": page_num, "item_nu": item_nu})
            logging.info(f"Completed scraping page {page_num}.")
            await asyncio.sleep(6)
            
    save_progress({"last_code_nu": last_code_nu})

async def scrape_dealer_info(page: Page, dealer_url: str) -> Optional[Dict[str, Any]]:
    retries = 3
    while retries > 0:
        try:
            logging.info(f"Scraping dealer info from {dealer_url}")
            await page.goto(dealer_url, {'waitUntil': 'networkidle0'})
            await page.waitForSelector('#content')
            await asyncio.sleep(6)

            phone_elements = await page.querySelectorAll('#content > div:nth-child(4) > div > div > div:nth-child(3) > div:nth-child(2) a')
            phone_numbers = await asyncio.gather(*[element.evaluate('el => el.innerText') for element in phone_elements])
            dealer_name = await page.evaluate('() => document.querySelector("#content > div:nth-child(3) > div:nth-child(2) > nav > ol > li:last-child > span").innerText')

            address = await page.evaluate('() => document.querySelector("#content > div:nth-child(4) > div > div > div:nth-child(1) > ul").innerText')
            website = await page.evaluate('() => document.querySelector("#content > div:nth-child(4) > div > div > div:nth-child(3) > div:nth-child(1) > a").href')
            rating = await page.evaluate('() => document.querySelector("#content > section:nth-child(1) > div > div:nth-child(2) > div:nth-child(2) > div:nth-child(2) > div > div:nth-child(1) > p").innerText')
            total_cars_text = await page.evaluate('() => document.querySelector("#content > section:nth-child(1) > div > div:nth-child(2) > div:nth-child(4) > button").innerText')

            dealer_info = {
                "name": dealer_name,
                "address": address,
                "phone": phone_numbers,
                "emails": [],
                "website": website,
                "rating": rating,
                "total_cars": int(total_cars_text.split()[1]),
                "powered_by": "None",
                "autotrader_profile": dealer_url
            }

            powered_by_text, emails = await check_website(page, dealer_info["website"])
            
            dealer_info["powered_by"] = powered_by_text

            if emails:
                dealer_info["emails"] = emails
            else:
                dealer_info["emails"] = ["N/A"]

            return dealer_info
        
        except Exception as e:
            logging.error(f"Error extracting dealer info: {str(e)}")
        
        retries -= 1
        logging.info(f"Retrying... {retries} attempts left")
        await asyncio.sleep(2)

    logging.error(f"Failed to scrape dealer info from {dealer_url} after 3 attempts")
    return None

async def check_website(page: Page, url: str) -> Tuple[str, List[str]]:
    if not url:
        logging.info("No URL provided for the dealer's website.")
        return "N/A", []

    powered_by_text = "Unknown"
    emails = []

    try:
        await page.goto(url, {'waitUntil': 'networkidle0'})
        await asyncio.sleep(3)

        async def is_cf_challenge() -> bool:
            try:
                body_text = await page.evaluate('() => document.body.innerText')
                title = await page.title()
                title_lower = title.lower()

                if "verify you are human" in body_text.lower():
                    return True
                if "just a moment" in title_lower or "checking your browser" in title_lower:
                    return True

                challenge_elements = await page.querySelectorAll("#cf-challenge-running, div[class*='challenge']")
                if challenge_elements:
                    return True
            except Exception:
                pass
            return False

        waited = 0
        max_wait_time = 120
        poll_interval = 5

        while await is_cf_challenge() and waited < max_wait_time:
            logging.info("Cloudflare challenge detected. Waiting for it to clear automatically...")
            await asyncio.sleep(poll_interval)
            waited += poll_interval

        if waited >= max_wait_time:
            logging.warning("Cloudflare challenge did not clear automatically within timeout.")
            print("\033[92mIf CAPTCHA is visible, please solve it in browser.\033[0m")
            input("\033[92mPress Enter after solving the CAPTCHA manually...\033[0m")
            await asyncio.sleep(5)

        page_text = await page.evaluate('() => document.body.innerText')

        try:
            element = await page.querySelector('.powered__by--autotrader')
            if element:
                powered_by_text = "Powered by AutoTrader"
        except Exception:
            pass

        if powered_by_text == "Unknown":
            try:
                element = await page.evaluateHandle('() => document.evaluate("//*[contains(text(), \'Powered by\')]", document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue')
                if element:
                    powered_by_text = await page.evaluate('el => el.innerText', element)
                    powered_by_text = powered_by_text.strip()
            except Exception:
                pass

        if powered_by_text == "Unknown" and ("Auto Trader" in page_text or "autotrader" in page_text):
            powered_by_text = "Possibly Powered by AutoTrader"

        # Check for email address in the page text
        emails = [word for word in page_text.split() if "@" in word and "." in word]
        if not len(emails) > 1:
            # search email address in google search results text
            template = f'site:{url.split("//")[-1].split("/")[0].replace("www.", "")} email OR contact OR "reach us" OR "get in touch" OR "contact us"'
            await page.goto(f"https://www.google.com/search?q={template}", {'waitUntil': 'networkidle0'})
            await asyncio.sleep(5)

            page_text = await page.evaluate('() => document.body.innerText')
            # Check for email address in the page text
            emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", page_text)
            emails = list(set(emails))
            
            # go back
            await page.goBack()
            await asyncio.sleep(5)

    except Exception as e:
        logging.error(f"Error checking website platform at {url}: {e}")

    finally:
        try:
            await page.goBack()
            await asyncio.sleep(2)
        except Exception as e:
            logging.warning(f"Could not navigate back: {e}")

    logging.info(f"'Powered by' text found: {powered_by_text}")
    return powered_by_text, emails
