import asyncio
from pyppeteer import connect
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

async def connect_browser():
    load_dotenv()
    
    browser_url = os.getenv('BROWSER_URL', 'http://localhost')
    browser_port = int(os.getenv('BROWSER_PORT', '9222'))
    
    print(f"🔗 Connecting to remote browser at {browser_url}:{browser_port}")
    
    # Check if the remote debugger is available
    if not is_chrome_debugger_available(browser_port):
        print(f"❌ Unable to connect to the remote browser at {browser_url}:{browser_port}. Is Chrome running with --remote-debugging-port={browser_port}?")
        exit(1)

    # Get the WebSocket endpoint
    try:
        response = requests.get(f'{browser_url}:{browser_port}/json/version')
        ws_endpoint = response.json()['webSocketDebuggerUrl']
        print(f"📡 Found WebSocket endpoint: {ws_endpoint}")
    except (requests.exceptions.RequestException, KeyError) as e:
        print(f"❌ Failed to get WebSocket endpoint: {str(e)}")
        exit(1)

    # Connect to browser using pyppeteer
    try:
        browser = await connect(browserWSEndpoint=ws_endpoint)
        print("🌐 Successfully connected to browser!")
        
        # Get default page or create new one
        pages = await browser.pages()
        page = pages[0] if pages else await browser.newPage()
        
        # Set common headers and settings
        await page.setExtraHTTPHeaders({
            'Accept-Language': 'en-US,en;q=0.9',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36'
        })

        # Enable request interception if needed
        # await page.setRequestInterception(True)
        
        return page, browser
    except Exception as e:
        print(f"❌ Failed to connect to browser: {str(e)}")
        exit(1)
