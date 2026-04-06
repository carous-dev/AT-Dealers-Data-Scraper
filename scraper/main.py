# Entry point for scraping
import logging
import asyncio
from typing import Optional
from pyppeteer.page import Page
from pyppeteer.browser import Browser

logging.basicConfig(level=logging.INFO)
from .parser import extract_dealer_info
from .utils import save_to_csv
from dotenv import load_dotenv
from scraper.browser import connect_browser
from scraper.codes import get_postcodes

load_dotenv()

async def run_scraper(page: Optional[Page] = None, browser: Optional[Browser] = None):
    if page is None or browser is None:
        logging.info("No page/browser provided, starting a new browser instance.")
        page, browser = await connect_browser()

    try:
        codes = get_postcodes()
        logging.info(f"Loaded {len(codes)} postcodes")
        
        dealers = await extract_dealer_info(page, codes)
        logging.info(f"Extracted {len(dealers)} dealers")
        save_to_csv(dealers)
        logging.info("\033[92mData saved successfully.\033[0m")
    except Exception as e:
        logging.error(f"\033[91mAn error occurred: {e}\033[0m")
        await browser.close()
    finally:
        if browser:
            await browser.close()
