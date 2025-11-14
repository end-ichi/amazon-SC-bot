import time, json
import argparse
from tqdm import tqdm
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from bs4 import BeautifulSoup
from app.find_data import AgentDeps, find_data
from app.common import human_sleep, terminal_hyperlink, DEBUG, WORK_DIR, AMAZON_DOMAIN, PROFILE_DIR


def looks_like_captcha(html: str) -> bool:
    """Detect if the given HTML content appears to be a CAPTCHA or bot check page."""
    # covers bot check and "sorry" pages
    needles = [
        "enter the characters you see below",
        "Type the characters you see in this image",
        "/errors/validateCaptcha",
        "To discuss automated access to Amazon data",
        "Robot Check",
    ]
    h = html.lower()
    return any(n.lower() in h for n in needles)


def make_driver():
    """Create and return a configured undetected Chrome WebDriver instance."""
    opts = uc.ChromeOptions()
    opts.add_argument(f"--user-data-dir={PROFILE_DIR}")       # keep cookies/session
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    # headed on purpose (avoid headless)
    driver = uc.Chrome(options=opts)
    driver.set_window_size(1280, 900)
    return driver


def extract_product_raw_data(driver, url, query, ids) -> AgentDeps:
    """Extract raw product data from the given product URL."""

    driver.get(url)
    WebDriverWait(driver, 20).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "span#productTitle"))
    )

    html = driver.page_source
    document_url = driver.execute_script("return document.URL") # this is notably different from `url` since Amazon redirected us
    id = document_url.split("/dp/")[1].split("/")[0]

    if DEBUG:
        print(f"Processing product ID: {id}")
        print(ids)

    if id in ids:
        return None
    else:
        if DEBUG:
            print("not skipped")
        ids.add(id)

    if looks_like_captcha(html):
        raise RuntimeError("Captcha on search page")
    
    soup = BeautifulSoup(html, "html.parser")

    img_urls = [el.select_one("img").get("src").split(".") for el in soup.select("li.item.imageThumbnail")]
    for split_url in img_urls:
        del split_url[-2] # remove size specifier
    img_urls = [".".join(split_url) for split_url in img_urls]

    price = soup.select_one("div#corePriceDisplay_desktop_feature_div")
    if price is None:
        print(f"Warning: no price found for {terminal_hyperlink('product', url)}")
        return None
    price = price.select_one("span.aok-offscreen")
    if price is None:
        print(f"Warning: no price found for {terminal_hyperlink('product', url)}")
        return None
    price = price.get_text(strip=True)
    if price is None:
        print(f"Warning: no price found for {terminal_hyperlink('product', url)}")
        return None

    description = "\n".join(
            el.get_text(strip=True) for el in soup.select_one("div#feature-bullets").select("span.a-list-item")
        ).strip()

    return AgentDeps(
        url=url,
        price=price,
        title=soup.select_one("span#productTitle").get_text(strip=True),
        description=description,
        img_urls=img_urls,
        query=query
    )


def search_and_collect_info(driver, query, max_results=10) -> list[AgentDeps]:
    """Search Amazon for the given query and collect raw product data for up to max_results unique products."""

    url = f"https://www.{AMAZON_DOMAIN}/s?k=" + query.replace(" ", "+")
    driver.get(url)
    WebDriverWait(driver, 20).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "div.s-main-slot"))
    )

    html = driver.page_source
    if looks_like_captcha(html):
        raise RuntimeError("Captcha on search page")
    soup = BeautifulSoup(html, "html.parser")

    ids = set() # avoid duplicates
    results = []

    cards = soup.select('div.s-widget-container[data-csa-c-type="item"]')
    pbar = tqdm(total=max_results, desc="Processing search results")
    for card in cards:

        human_sleep()

        a = card.select_one("a.a-link-normal.s-no-outline")
        href = a.get("href", "")
        href = f"https://{AMAZON_DOMAIN}{href}"

        res = extract_product_raw_data(driver, href, query, ids)
        if res is not None:
            results.append(res)
            # update progress to reflect number of unique IDs collected (len(ids))
            pbar.update(1)
        else:
            if DEBUG:
                print(f"Skipping duplicate link: {terminal_hyperlink('link', href)}")

        if len(results) >= max_results:
            break

    pbar.close()
    return results


def run(query, max_results, stage):
    """Run the main scraping and data extraction process for the given query."""

    driver = make_driver()
    try:
        raw_data: list[AgentDeps] = search_and_collect_info(driver, query, max_results=max_results)

        results = []

        for data in raw_data:
            try:
                price_per_gram = find_data(data, stage)
            except Exception as e:
                print(f"Error processing {terminal_hyperlink('product', data.url)}: {e}")
                price_per_gram = None
            results.append({
                "url": data.url,
                "price_per_gram": price_per_gram,
            })

        # sort by price per gram
        results.sort(key=lambda x: x["price_per_gram"] if x["price_per_gram"] is not None else float('inf'), reverse=True)

        with open("results.json", "w") as f:
            json.dump(results, f, indent=2)

        # tabulate in console
        print(f"\n\n{'Price per gram':>15} | URL")
        print("-" * 40)
        for r in results:
            ppg = f"{r['price_per_gram']:.4f} €/g" if r['price_per_gram'] is not None else "N/A"
            print(f"{ppg:>15} | {terminal_hyperlink('link', r['url'])}")
        
    finally:
        driver.quit()


def browser_debug():
    """Open a browser window with the configured profile for debugging purposes."""
    
    driver = make_driver()
    try:
        # Keep the script alive while the browser window is open.
        # Accessing driver.current_url will raise if the browser is closed.
        while True:
            try:
                _ = driver.current_url
            except Exception:
                break
            time.sleep(1)
    finally:
        driver.quit()


if __name__ == "__main__":
    
    parser = argparse.ArgumentParser(description="Simple Amazon scraper")
    parser.add_argument('-b', '--browser-debug', action='store_true', help='Opens the browser with the respective profile for debugging purposes.')
    parser.add_argument('-q', '--query', default=None, help='Search query to run (required unless --browser-debug is used)')
    parser.add_argument('-m', '--max-results', type=int, default=10, help='Max number of results to fetch (default 10).')
    parser.add_argument('-s', '--stage', type=int, default=2, help='1 = Start with only title and description, 2 = Skip directly to OCR stage (Default), 3 = Skip directly to image stage.')
    args = parser.parse_args()

    if args.browser_debug:
        browser_debug()
    else:
        if not args.query:
            parser.error('the following arguments are required: query')
        run(args.query, args.max_results, args.stage)
