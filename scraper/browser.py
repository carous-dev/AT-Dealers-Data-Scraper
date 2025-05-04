from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium_stealth import stealth
import os
import requests
from dotenv import load_dotenv

def is_chrome_debugger_available(port=9222):
    try:
        response = requests.get(f'http://localhost:{port}/json/version', timeout=2)
        if response.status_code == 200:
            print("✅ Chrome remote debugger is available!")
            return True
    except requests.exceptions.RequestException:
        pass

    print("❌ Chrome remote debugger is NOT available.")
    exit(1)

def connect_browser():
    load_dotenv()
    options = Options()

    browser_url = os.getenv('BROWSER_URL')
    browser_port = int(os.getenv('BROWSER_PORT'))
    full_address = f"{browser_url}:{browser_port}"

    print(f"🔗 Connecting to remote browser at {full_address}")
    options.debugger_address = full_address

    # Check if the remote debugger is available
    if not is_chrome_debugger_available(browser_port):
        print(f"❌ Unable to connect to the remote browser at {full_address}. Is Chrome running with --remote-debugging-port={browser_port}?")
        exit(1)

    driver = webdriver.Chrome(options=options)

    # Apply network + stealth tweaks
    driver.execute_cdp_cmd("Network.enable", {})

    stealth(driver,
        languages=["en-US", "en"],
        vendor="Google Inc.",
        platform="Win32",
        webgl_vendor="Intel Inc.",
        renderer="Intel Iris OpenGL Engine",
        fix_hairline=True,
    )

    return driver
