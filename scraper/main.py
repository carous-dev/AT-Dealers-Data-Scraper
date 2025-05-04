# Entry point for scraping
import logging
logging.basicConfig(level=logging.INFO)
from .parser import extract_dealer_info
from .utils import save_to_csv
# Load environment variables safely from .env file
from dotenv import load_dotenv
import os
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from scraper.browser import connect_browser
load_dotenv()

def run_scraper(driver=None):
    if driver is None:
        logging.info("No driver provided, starting a new browser instance.")
        driver = connect_browser()

    try:
        dealers = extract_dealer_info(driver)
        logging.info(f"Extracted {len(dealers)} dealers")
        save_to_csv(dealers)
        logging.info("\033[92mData saved successfully.\033[0m")
    except Exception as e:
        logging.error(f"\033[91mAn error occurred: {e}\033[0m")
        driver.quit()
