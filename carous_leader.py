# 🔥 CLI runner (calls scraper.main)
from scraper.main import run_scraper
import os
import subprocess
import signal
import sys
from dotenv import load_dotenv

if __name__ == '__main__':
    # Load environment variables from .env file
    load_dotenv()

    # Validate CHROME_PATH is set
    CHROME_PATH = os.getenv("CHROME_PATH")
    if not CHROME_PATH:
        print("Error: CHROME_PATH is not set. Please define it in your .env file.")
        sys.exit(1)

    USER_DATA_DIR = os.path.join(os.getcwd(), "ChromeRemote")

    # Launch Chrome with remote debugging
    chrome_process = subprocess.Popen(
        [
            CHROME_PATH,
            "--remote-debugging-port=9222",
            f"--user-data-dir={USER_DATA_DIR}",
            "--start-maximized",
            "--disable-extensions",
        ]
    )

    # Exit gracefully on Ctrl+C
    def exit_gracefully(signum, frame):
        print("Exiting...")
        chrome_process.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, exit_gracefully)
    # Run the scraper
    run_scraper()
