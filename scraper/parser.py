# Parses dealer info from AutoTrader listings
import logging
import json
import os
import time
import pandas as pd
from selenium.webdriver.common.by import By
from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import re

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

def extract_dealer_info(driver, postcodes):
    
    for index, postcode in enumerate(postcodes):
        last_code_nu, last_page, item_nu  = load_progress()
        postcode = postcodes[last_code_nu - 1] if last_code_nu else postcode

        start_page = f"https://www.autotrader.co.uk/cars/dealers/search?sort=with-retailer-reviews&advertising-locations=at_cars&forSale=on&toOrder=on&radius=1501&make=&model=&postcode={postcode}"

        driver.get(start_page)
        WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.TAG_NAME, "body")))

        if is_cloudflare_challenge(driver):
            logging.warning("Cloudflare challenge detected. Please solve it in the browser.")
            print("\033[92mIf CAPTCHA is visible, please solve it in browser.\033[0m")
            input("\033[92mPress Enter after solving the CAPTCHA manually...\033[0m")
            time.sleep(5)

        WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CSS_SELECTOR, "#content")))
        time.sleep(6)

        pagination_text = driver.find_element(By.XPATH, '//*[@id="content"]/div/article/div[2]/div[1]/div[1]/p').text
        total_pages = int(pagination_text.split()[-1].replace(',', '')) + 1

        last_code_nu, last_page, item_nu = load_progress()
        if last_page > total_pages:
            logging.warning(f"Last page {last_page} exceeds total pages {total_pages}. Resetting to 1.")
            last_page = 1

        for page in range(last_page, total_pages + 1):
            logging.info(f"Scraping page {page} of {total_pages}")
            driver.get(f"{start_page}&page={page}")
            WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CSS_SELECTOR, "#content")))
            time.sleep(6)

            dealer_urls = [element.get_attribute("href") for element in driver.find_elements(By.XPATH, '//*[@id="content"]/div/article/div[2]/ul/li/div/header/h3/a')]
            logging.info(f"Found {len(dealer_urls)} dealers on page {page}")

            if not dealer_urls:
                logging.warning(f"No dealer found on page {page}. Exiting.")
                save_progress(index, 1, 1)
                exit(0)

            for index in range(item_nu - 1, len(dealer_urls)):
                try:
                    dealer_url = dealer_urls[index]
                    dealer_info = scrape_dealer_info(driver, dealer_url)
                    # print(f"\033[92mScraped dealer info: {dealer_info}\033[0m")
                    if dealer_info:
                        save_to_csv(dealer_info)
                    item_nu = index + 1
                    save_progress({"last_page": page, "item_nu": item_nu})
                    time.sleep(10)
                except NoSuchElementException as e:
                    logging.error(f"Error extracting dealer info: {e}")
                    continue

            item_nu = 1
            save_progress({"last_page": page, "item_nu": item_nu})
            logging.info(f"Completed scraping page {page}.")
            time.sleep(6)
    save_progress({"last_code_nu": last_code_nu})

def scrape_dealer_info(driver, dealer_url):
    retries = 3
    while retries > 0:
        try:
            logging.info(f"Scraping dealer info from {dealer_url}")
            driver.get(dealer_url)
            WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CSS_SELECTOR, "#content")))
            time.sleep(6)

            phone_elements = driver.find_elements(By.XPATH, '//*[@id="content"]/div[4]/div/div/div[3]/div[2]//a')
            phone_numbers = [phone.text for phone in phone_elements]
            dealer_name = driver.find_element(By.XPATH, '//*[@id="content"]/div[3]/div[2]/nav/ol/li[last()]/span').text

            dealer_info = {
                "name": dealer_name,
                "address": driver.find_element(By.XPATH, '//*[@id="content"]/div[4]/div/div/div[1]/ul').text,
                "phone": phone_numbers,
                "emails": [],
                "website": driver.find_element(By.XPATH, '//*[@id="content"]/div[4]/div/div/div[3]/div[1]/a').get_attribute("href"),
                "rating": driver.find_element(By.XPATH, '//*[@id="content"]/section[1]/div/div[2]/div[2]/div[2]/div/div[1]/p').text,
                "total_cars": int(driver.find_element(By.XPATH, '//*[@id="content"]/section[1]/div/div[2]/div[4]/button').text.split()[1]),
                "powered_by": "None",
                "autotrader_profile": dealer_url
            }

            powered_by_text, emails = check_website(driver, dealer_info["website"])
            
            dealer_info["powered_by"] = powered_by_text

            if emails:
                dealer_info["emails"] = emails
            else:
                # logging.warning(f"No email found for dealer: {dealer_name}")

            return dealer_info
        except NoSuchElementException as e:
            logging.error(f"Error extracting dealer info: {e.msg}")
        except Exception as e:
            logging.error(f"Unexpected error: {e}")
        retries -= 1
        logging.info(f"Retrying... {retries} attempts left")
        time.sleep(2)

    logging.error(f"Failed to scrape dealer info from {dealer_url} after 3 attempts")
    return None

def check_website(driver, url):
    if not url:
        logging.info("No URL provided for the dealer's website.")
        return "N/A"

    powered_by_text = "Unknown"
    emails = []

    try:
        driver.get(url)
        WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        time.sleep(3)

        def is_cf_challenge():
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

        waited = 0
        max_wait_time = 120
        poll_interval = 5

        while is_cf_challenge() and waited < max_wait_time:
            logging.info("Cloudflare challenge detected. Waiting for it to clear automatically...")
            time.sleep(poll_interval)
            waited += poll_interval

        if waited >= max_wait_time:
            logging.warning("Cloudflare challenge did not clear automatically within timeout.")
            print("\033[92mIf CAPTCHA is visible, please solve it in browser.\033[0m")
            input("\033[92mPress Enter after solving the CAPTCHA manually...\033[0m")
            time.sleep(5)

        page_text = driver.find_element(By.TAG_NAME, "body").text

        try:
            element = driver.find_element(By.CLASS_NAME, "powered__by--autotrader")
            if element:
                powered_by_text = "Powered by AutoTrader"
        except NoSuchElementException:
            pass

        if powered_by_text == "Unknown":
            try:
                element = driver.find_element(By.XPATH, '//*[contains(text(), "Powered by")]')
                powered_by_text = element.text.strip() if element else "Unknown"
            except NoSuchElementException:
                pass

        if powered_by_text == "Unknown" and ("Auto Trader" in page_text or "autotrader" in page_text):
            powered_by_text = "Possibly Powered by AutoTrader"

        # Check for email address in the page text
        emails = [word for word in page_text.split() if "@" in word and "." in word]
        if not len(emails) > 1:
            # search email address in google search results text
            template = f'site:{url.split("//")[-1].split("/")[0].replace("www.", "")} email OR contact OR "reach us" OR "get in touch" OR "contact us"'
            # print(f"\033[92mSearching for email address in Google: {template}\033[0m")
            driver.get(f"https://www.google.com/search?q={template}")
            WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(5)

            page_text = driver.find_element(By.TAG_NAME, "body").text
            # Check for email address in the page text
            emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", page_text)
            emails = list(set(emails))
            # go back
            driver.back()
            WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(5)

    except Exception as e:
        logging.error(f"Error checking website platform at {url}: {e}")

    finally:
        try:
            driver.back()
            WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
            time.sleep(2)
        except Exception as e:
            logging.warning(f"Could not navigate back: {e}")

    logging.info(f"'Powered by' text found: {powered_by_text}")
    return [powered_by_text, emails]
