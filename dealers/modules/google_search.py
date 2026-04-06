"""Simple Google search scraper.

This module provides a small utility to query Google Search by scraping
the HTML results page. It's intended for short, low-volume queries like
"site:autotrader.co.uk/dealers auckland".

Notes / contract:
- Function: search(query, num_results=10, lang='en', sleep=1.0)
- Returns: list of dicts with keys: 'title', 'link', 'snippet'
- Error modes: raises requests exceptions on network errors.
- Limitations: scraping Google may be flaky or trigger CAPTCHAs; use
  sparingly and consider the official API for higher volume.

"""
from __future__ import annotations

import time
import logging
from typing import List, Dict, Optional
from urllib.parse import urlparse, parse_qs, quote_plus

import requests
from bs4 import BeautifulSoup

LOGGER = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def _make_selenium_driver(headless: bool = True, driver_path: Optional[str] = None, use_webdriver_manager: bool = True):
    """Create and return a Chrome WebDriver similar to vehicles_scraper.py.

    Returns a selenium.webdriver.Chrome instance. Caller is responsible for
    calling .quit() when done.
    """
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except Exception as e:
        raise RuntimeError("selenium is required for Selenium-based search: %s" % e)

    options = Options()
    try:
        if headless:
            options.add_argument("--headless=new")
    except Exception:
        if headless:
            options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    # set a common User-Agent
    try:
        options.add_argument(f"--user-agent={USER_AGENT}")
    except Exception:
        pass

    service = None
    try:
        if use_webdriver_manager:
            from webdriver_manager.chrome import ChromeDriverManager
            service = Service(ChromeDriverManager().install())
        else:
            service = Service(driver_path) if driver_path else Service()
    except Exception:
        try:
            service = Service()
        except Exception:
            service = None

    try:
        if service:
            driver = webdriver.Chrome(service=service, options=options)
        else:
            driver = webdriver.Chrome(options=options)
    except Exception as e:
        raise RuntimeError(f"Failed to start Chrome WebDriver: {e}")

    return driver


def search_with_driver(
    query: str,
    num_results: int = 10,
    lang: str = 'en',
    sleep: float = 1.0,
    headless: bool = True,
    driver_path: Optional[str] = None,
    use_webdriver_manager: bool = True,
    timeout: float = 15.0,
    simulate_typing: bool = True,
):
    """Perform search using Selenium to render the page and return parsed results.

    Mirrors the vehicles_scraper pattern for creating a Chrome driver via
    webdriver_manager when available.
    """
    try:
        driver = _make_selenium_driver(headless=headless, driver_path=driver_path, use_webdriver_manager=use_webdriver_manager)
    except Exception as e:
        LOGGER.debug("Selenium unavailable or failed to start: %s", e)
        # fallback to requests-based scraping
        return _search_requests(query, num_results=num_results, lang=lang, sleep=sleep)

    try:

        # small polite pause
        if sleep and sleep > 0:
            time.sleep(sleep)

        num = min(max(1, num_results), 100)

        page = ''

        # Prefer a human-like interaction: open google.com, type query char-by-char,
        # then press Enter. This is more likely to mimic a real user than loading
        # a pre-built search URL. If this approach fails, fall back to URL navigation.
        if simulate_typing:
            try:
                from selenium.webdriver.common.by import By
                from selenium.webdriver.common.keys import Keys
                from selenium.webdriver.support.ui import WebDriverWait
                from selenium.webdriver.support import expected_conditions as EC
                import random as _random

                try:
                    driver.set_page_load_timeout(timeout)
                except Exception:
                    pass

                try:
                    driver.get("https://www.google.com/")
                except Exception:
                    LOGGER.debug("Driver.get failed for google.com (typing flow)")

                # wait for search input to appear
                try:
                    wait = WebDriverWait(driver, min(8, int(timeout)))
                    search_el = wait.until(EC.presence_of_element_located((By.NAME, "q")))
                except Exception:
                    # Can't find search box; fallback to URL navigation
                    raise

                try:
                    # click to focus
                    driver.execute_script("arguments[0].focus();", search_el)
                except Exception:
                    pass

                # attempt to perform some small mouse moves and scrolls to simulate human behaviour
                try:
                    from selenium.webdriver.common.action_chains import ActionChains
                    actions = ActionChains(driver)
                    try:
                        actions.move_to_element(search_el).perform()
                    except Exception:
                        try:
                            driver.execute_script('arguments[0].scrollIntoView({block:"center"});', search_el)
                        except Exception:
                            pass
                    # small random micro-movements around the element
                    try:
                        for _ in range(_random.randint(1, 3)):
                            dx = _random.randint(-20, 20)
                            dy = _random.randint(-10, 10)
                            try:
                                actions.move_by_offset(dx, dy).perform()
                                time.sleep(_random.uniform(0.03, 0.12))
                            except Exception:
                                pass
                    except Exception:
                        pass
                except Exception:
                    # ActionChains may not be available; ignore
                    pass

                # type characters with tiny random delays to simulate human typing,
                # interspersed with occasional small scrolls and focus changes
                try:
                    for ch in str(query):
                        try:
                            search_el.send_keys(ch)
                        except Exception:
                            # try focusing then sending
                            try:
                                search_el.click()
                                search_el.send_keys(ch)
                            except Exception:
                                raise
                        # random small scroll occasionally
                        if _random.random() < 0.07:
                            try:
                                driver.execute_script(f"window.scrollBy(0, {_random.randint(-60,60)});")
                            except Exception:
                                pass
                        # occasional focus change: click body then refocus
                        if _random.random() < 0.06:
                            try:
                                body = driver.find_element(By.TAG_NAME, 'body')
                                try:
                                    body.click()
                                except Exception:
                                    driver.execute_script('document.body.focus();')
                                time.sleep(_random.uniform(0.04, 0.12))
                                try:
                                    search_el.click()
                                except Exception:
                                    try:
                                        driver.execute_script('arguments[0].focus();', search_el)
                                    except Exception:
                                        pass
                            except Exception:
                                pass
                        time.sleep(_random.uniform(0.04, 0.18))
                    # small pause before submitting
                    time.sleep(_random.uniform(0.15, 0.4))
                    search_el.send_keys(Keys.RETURN)
                except Exception:
                    # if send_keys fails, raise to fallback
                    raise

                # wait for results block
                try:
                    wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, 'div.g')))
                except Exception:
                    # allow some extra time, then continue
                    time.sleep(1.0)

                page = driver.page_source or ''
                if _is_captcha_page(page):
                    LOGGER.warning('Google returned a page that looks like a CAPTCHA or anti-bot page (Selenium typing)')
                    page = ''
                # optionally scroll a bit to mimic reading
                try:
                    driver.execute_script('window.scrollBy(0, window.innerHeight / 4);')
                    time.sleep(0.3)
                except Exception:
                    pass
            except Exception:
                # typing flow failed; fall back to URL-based navigation below
                page = ''

        # Fallback: direct URL navigation to the search page (existing behaviour)
        if not page:
            try:
                q = quote_plus(query)
                url = f"https://www.google.com/search?q={q}&num={num}&hl={lang}"
                try:
                    driver.set_page_load_timeout(timeout)
                except Exception:
                    pass
                try:
                    driver.get(url)
                except Exception:
                    LOGGER.debug("Driver.get failed for url: %s", url)
                page = driver.page_source or ''
            except Exception:
                page = ''
        if _is_captcha_page(page):
            LOGGER.warning('Google returned a page that looks like a CAPTCHA or anti-bot page (Selenium)')
            # Attempt to prompt the user to solve the CAPTCHA manually. This may
            # relaunch a headful driver if the current one is headless so the
            # user can interact with the browser controlled by Selenium.
            # Build a best-effort URL to show the user (fallback to a basic search URL).
            try:
                try:
                    search_url = url  # defined in fallback block when used
                except Exception:
                    search_url = 'https://www.google.com/search?q=' + quote_plus(query)
                driver, solved = _prompt_solve_captcha(driver, query, search_url, headless, driver_path, use_webdriver_manager)
                if not solved:
                    return []
                # If solved, refresh and re-read page
                try:
                    driver.refresh()
                except Exception:
                    pass
                page = driver.page_source or ''
                if _is_captcha_page(page):
                    LOGGER.warning('CAPTCHA still present after manual attempt')
                    return []
            except Exception:
                LOGGER.exception('Failed while handling CAPTCHA prompt')
                return []

        soup = BeautifulSoup(page, 'lxml')

        results: List[Dict[str, str]] = []
        # Primary selector: search result blocks
        for g in soup.select('div.g'):
            h3 = g.find('h3')
            a = g.find('a', href=True)
            if not h3 or not a:
                continue
            title = h3.get_text(strip=True)
            href = a['href']
            link = _extract_link(href)
            snippet = ''
            snippet_el = g.select_one('.IsZvec') or g.select_one('.VwiC3b') or g.find('span', {'class': 'aCOpRe'})
            if snippet_el:
                snippet = snippet_el.get_text(' ', strip=True)
            results.append({'title': title, 'link': link, 'snippet': snippet})
            if len(results) >= num_results:
                break

        # fallback anchors with h3
        if not results:
            for a in soup.select('a'):
                h3 = a.find('h3')
                if not h3:
                    continue
                href = a.get('href')
                if not href:
                    continue
                link = _extract_link(href)
                title = h3.get_text(strip=True)
                parent = a.parent
                snippet = ''
                if parent:
                    s = parent.select_one('.VwiC3b') or parent.select_one('.IsZvec')
                    if s:
                        snippet = s.get_text(' ', strip=True)
                results.append({'title': title, 'link': link, 'snippet': snippet})
                if len(results) >= num_results:
                    break

        return results
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def _search_requests(query: str, num_results: int = 10, lang: str = 'en', sleep: float = 1.0) -> List[Dict[str, str]]:
    """Original requests-based search implementation (kept as a fallback)."""
    headers = {'User-Agent': USER_AGENT}
    params = {'q': query, 'num': str(min(max(1, num_results), 100)), 'hl': lang}

    # small polite pause
    if sleep and sleep > 0:
        time.sleep(sleep)

    resp = requests.get('https://www.google.com/search', params=params, headers=headers, timeout=15)
    resp.raise_for_status()

    if _is_captcha_page(resp.text):
        LOGGER.warning('Google returned a page that looks like a CAPTCHA or anti-bot page')
        # return empty list to avoid throwing on suspected blocks
        return []

    soup = BeautifulSoup(resp.text, 'lxml')

    results: List[Dict[str, str]] = []

    # Primary selector: search result blocks
    for g in soup.select('div.g'):
        # title is usually in an <h3>
        h3 = g.find('h3')
        a = g.find('a', href=True)
        if not h3 or not a:
            continue
        title = h3.get_text(strip=True)
        href = a['href']
        link = _extract_link(href)

        # snippet: attempt a few selectors used by Google
        snippet = ''
        snippet_el = g.select_one('.IsZvec') or g.select_one('.VwiC3b') or g.find('span', {'class': 'aCOpRe'})
        if snippet_el:
            snippet = snippet_el.get_text(' ', strip=True)

        results.append({'title': title, 'link': link, 'snippet': snippet})
        if len(results) >= num_results:
            break

    # fallback: search for anchor tags with <h3> inside
    if not results:
        for a in soup.select('a'):
            h3 = a.find('h3')
            if not h3:
                continue
            href = a.get('href')
            if not href:
                continue
            link = _extract_link(href)
            title = h3.get_text(strip=True)
            # attempt to find a nearby snippet
            parent = a.parent
            snippet = ''
            if parent:
                s = parent.select_one('.VwiC3b') or parent.select_one('.IsZvec')
                if s:
                    snippet = s.get_text(' ', strip=True)
            results.append({'title': title, 'link': link, 'snippet': snippet})
            if len(results) >= num_results:
                break

    return results


def _extract_link(href: str) -> str:
    """Extract a usable URL from a Google-style href.

    Google often uses /url?q=ENCODED_URL&...; return the target URL when
    possible, otherwise return href unchanged.
    """
    if not href:
        return href
    # handle common Google redirect form
    if href.startswith('/url?') or href.startswith('/search?'):
        try:
            parsed = parse_qs(urlparse(href).query)
            q = parsed.get('q')
            if q:
                return q[0]
        except Exception:
            return href
    return href


def _is_captcha_page(text: str) -> bool:
    lower = (text or '').lower()
    if 'unusual traffic' in lower or 'to continue, please' in lower or 'our systems have detected' in lower:
        return True
    return False


def _prompt_solve_captcha(driver, query: str, url: Optional[str], headless: bool, driver_path: Optional[str], use_webdriver_manager: bool, max_wait: int = 300):
    """Alert the user about a CAPTCHA and wait for manual solving.

    Behaviour:
    - If the current driver is headless, attempt to start a new headful driver so
      the user can interact with the browser controlled by Selenium.
    - Navigate to the provided url (or google.com if None) and prompt the user on
      the terminal to solve the CAPTCHA. Poll the page until the CAPTCHA no
      longer appears or the user confirms by pressing Enter.

    Returns True if CAPTCHA appears resolved (page no longer looks like CAPTCHA),
    False if we give up.
    """
    try:
        LOGGER.info("CAPTCHA detected for query '%s'. Preparing interactive browser for manual solving...", query)
    except Exception:
        pass

    try:
        # If driver was headless, attempt to replace it with a headful instance
        # so the user can interact. If starting a headful driver fails, fall
        # back to opening the system browser to the same URL as a last resort.
        need_new = False
        try:
            # try attribute check; some drivers expose .capabilities
            caps = getattr(driver, 'capabilities', None)
            if caps and isinstance(caps, dict):
                browser_name = caps.get('browserName')
                # heuristic: if headless flag present in caps or options, prefer relaunch
                # we can't reliably detect headless here, so use the headless param
                if headless:
                    need_new = True
        except Exception:
            need_new = False

        if need_new:
            try:
                try:
                    driver.quit()
                except Exception:
                    pass
                new_driver = _make_selenium_driver(headless=False, driver_path=driver_path, use_webdriver_manager=use_webdriver_manager)
                driver = new_driver
            except Exception:
                LOGGER.exception("Failed to start headful WebDriver for manual CAPTCHA solving; falling back to opening system browser")
                try:
                    import webbrowser
                    dest = url or 'https://www.google.com'
                    webbrowser.open_new_tab(dest)
                except Exception:
                    pass

        # Navigate to URL if provided
        try:
            dest = url or ('https://www.google.com/search?q=' + quote_plus(query))
            try:
                driver.get(dest)
            except Exception:
                LOGGER.debug("Failed to navigate Selenium driver to %s during CAPTCHA handling", dest)
        except Exception:
            pass

        # Prompt user to solve
        try:
            print('\n=== CAPTCHA detected ===')
            print('A CAPTCHA was detected for your automated Google query.')
            print('Please solve the CAPTCHA in the opened browser window. After solving, return here and press ENTER to continue, or type S then ENTER to skip.')
            user = input('Press ENTER after solving the CAPTCHA (or S to skip): ').strip().lower()
            if user == 's':
                LOGGER.info('User chose to skip CAPTCHA resolution')
                return driver, False
        except Exception:
            # If input fails (no tty), fallback to polling for a short period
            LOGGER.info('No interactive terminal available; polling page for up to %s seconds', max_wait)

        # Poll until CAPTCHA no longer detected or timeout
        deadline = time.time() + max_wait
        while time.time() < deadline:
            try:
                try:
                    driver.refresh()
                except Exception:
                    pass
                page = driver.page_source or ''
                if not _is_captcha_page(page):
                    LOGGER.info('CAPTCHA appears cleared; resuming automated flow')
                    return driver, True
            except Exception:
                pass
            time.sleep(3)
        LOGGER.warning('Timed out waiting for CAPTCHA to be solved')
        return driver, False
    except Exception:
        LOGGER.exception('Unexpected error in CAPTCHA prompt handler')
        return driver, False


def search(query: str, num_results: int = 10, lang: str = 'en', sleep: float = 1.0) -> List[Dict[str, str]]:
    """Perform a simple Google search by scraping the results page.

    Args:
        query: search query string (e.g. "site:autotrader.co.uk/dealers auckland").
        num_results: approximate number of results to return (Google may limit).
        lang: language code for the results (passed as hl parameter).
        sleep: seconds to sleep before the request (useful to throttle usage).

    Returns:
        List of result dicts: {'title': ..., 'link': ..., 'snippet': ...}

    Raises:
        requests.RequestException on network errors.

    Warning: This is a lightweight scraper. For production or high-volume
    use, use an official API or a paid SERP provider.
    """
    # For better reliability use Selenium when available (mirrors vehicles_scraper.py pattern).
    return search_with_driver(query, num_results=num_results, lang=lang, sleep=sleep)

    results: List[Dict[str, str]] = []

    # Primary selector: search result blocks
    for g in soup.select('div.g'):
        # title is usually in an <h3>
        h3 = g.find('h3')
        a = g.find('a', href=True)
        if not h3 or not a:
            continue
        title = h3.get_text(strip=True)
        href = a['href']
        link = _extract_link(href)

        # snippet: attempt a few selectors used by Google
        snippet = ''
        snippet_el = g.select_one('.IsZvec') or g.select_one('.VwiC3b') or g.find('span', {'class': 'aCOpRe'})
        if snippet_el:
            snippet = snippet_el.get_text(' ', strip=True)

        results.append({'title': title, 'link': link, 'snippet': snippet})
        if len(results) >= num_results:
            break

    # fallback: search for anchor tags with <h3> inside
    if not results:
        for a in soup.select('a'):
            h3 = a.find('h3')
            if not h3:
                continue
            href = a.get('href')
            if not href:
                continue
            link = _extract_link(href)
            title = h3.get_text(strip=True)
            # attempt to find a nearby snippet
            parent = a.parent
            snippet = ''
            if parent:
                s = parent.select_one('.VwiC3b') or parent.select_one('.IsZvec')
                if s:
                    snippet = s.get_text(' ', strip=True)
            results.append({'title': title, 'link': link, 'snippet': snippet})
            if len(results) >= num_results:
                break

    return results


if __name__ == '__main__':
    # quick CLI example for manual runs
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument('query', nargs='+', help='query terms (wrap in quotes when needed)')
    p.add_argument('--n', type=int, default=5, help='number of results')
    args = p.parse_args()
    q = ' '.join(args.query)
    res = search_with_driver(q, num_results=args.n)
    for i, r in enumerate(res, 1):
        print(f"{i}. {r['title']}")
        print(r['link'])
        if r.get('snippet'):
            print(r['snippet'])
        print()
