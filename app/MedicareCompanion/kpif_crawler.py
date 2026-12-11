"""
KPIF Knowledge Base – Link Crawler
───────────────────────────────────
Crawls the KPIF Knowledge Base RoboHelp site to discover all
navigable page URLs.  Output is saved to crawl_kpif_links.json.

Usage:
    python -m app.MedicareCompanion.kpif_crawler
    # or set env vars:
    #   CRAWL_URL   – starting URL  (default: KPIF Knowledge Base home)
    #   CRAWL_DEPTH – max depth     (default: 4)
    #   OUTPUT_FILE – output path   (default: crawl_kpif_links.json)
"""

import json
import os
import time
from collections import defaultdict
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

# Default starting URL for the KPIF Knowledge Base
KPIF_START_URL = (
    "http://10.15.4.23:8080/KPIF/KPIF/server/general/projects_responsive/"
    "KPIF%20Knowledge%20Base/index.htm?&type=responsivehelp&area=general"
    "&ctxid=&project=KPIF%20Knowledge%20Base"
    "#t=Home.htm&type=responsivehelp&area=general"
    "&project=KPIF%20Knowledge%20Base&ux=search"
)


class KPIFCrawler:
    def __init__(self, start_url, max_depth=4):
        self.start_url = start_url
        self.max_depth = max_depth
        self.visited_urls = set()
        self.url_index = defaultdict(dict)
        self.setup_selenium()

    def setup_selenium(self):
        """Setup Selenium WebDriver with Chrome"""
        chrome_options = Options()
        chrome_options.add_argument("--headless")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_argument("--window-size=1920,1080")
        chrome_options.add_argument(
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36"
        )
        chrome_options.add_argument("--disable-extensions")
        chrome_options.add_argument("--disable-software-rasterizer")

        try:
            self.driver = webdriver.Chrome(
                service=Service(ChromeDriverManager().install()),
                options=chrome_options,
            )
            self.driver.set_page_load_timeout(30)
        except Exception as e:
            print(f"Error setting up Chrome driver: {e}")
            raise

    def is_valid_url(self, url):
        """Check if URL belongs to the same host"""
        try:
            parsed_start = urlparse(self.start_url)
            parsed_url = urlparse(url)
            return (
                parsed_url.netloc == parsed_start.netloc
                and parsed_url.scheme in ["http", "https"]
            )
        except Exception:
            return False

    def get_dynamic_content(self, url):
        """Get page content using Selenium for JS-rendered pages"""
        try:
            self.driver.get(url)
            WebDriverWait(self.driver, 10).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            time.sleep(2)

            # Expand any dropdowns / accordions
            dropdowns = self.driver.find_elements(
                By.CSS_SELECTOR, "select, [role='listbox'], .dropdown"
            )
            for dd in dropdowns:
                try:
                    self.driver.execute_script("arguments[0].click();", dd)
                    time.sleep(1)
                except Exception:
                    continue

            return self.driver.page_source
        except Exception as e:
            print(f"Error loading {url}: {e}")
            return None

    def extract_content(self, url, depth=0):
        """Recursively extract content and follow links"""
        if depth > self.max_depth or url in self.visited_urls or not self.is_valid_url(url):
            return

        print(f"Crawling: {url} (Depth: {depth})")
        self.visited_urls.add(url)

        html_content = self.get_dynamic_content(url)
        if not html_content:
            return

        soup = BeautifulSoup(html_content, "lxml")
        text_content = " ".join(soup.stripped_strings)

        links = []
        for a_tag in soup.find_all("a", href=True):
            href = a_tag.get("href")
            full_url = urljoin(url, href)
            if self.is_valid_url(full_url):
                links.append({"text": a_tag.get_text(strip=True), "url": full_url})

        self.url_index[url] = {
            "title": soup.title.string if soup.title else url,
            "text": text_content,
            "links": links,
            "depth": depth,
        }

        for link in links:
            self.extract_content(link["url"], depth + 1)

    def crawl(self):
        """Start the crawling process"""
        try:
            self.extract_content(self.start_url)
        except Exception as e:
            print(f"Crawling error: {e}")
        finally:
            if hasattr(self, "driver"):
                self.driver.quit()

    def save_index(self, filename="crawl_kpif_links.json"):
        """Save the crawled index to a JSON file"""
        output_dir = os.path.dirname(filename) or "."
        os.makedirs(output_dir, exist_ok=True)
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(self.url_index, f, indent=2, ensure_ascii=False)


def main():
    start_url = os.getenv("CRAWL_URL") or KPIF_START_URL
    max_depth = int(os.getenv("CRAWL_DEPTH", "4"))

    script_dir = os.path.dirname(os.path.abspath(__file__))
    output_file = os.getenv("OUTPUT_FILE", os.path.join(script_dir, "crawl_kpif_links.json"))

    crawler = KPIFCrawler(start_url, max_depth)
    crawler.crawl()
    crawler.save_index(filename=output_file)

    print(f"\nCrawling completed!")
    print(f"Total pages crawled: {len(crawler.visited_urls)}")
    print(f"Results saved to {output_file}")


if __name__ == "__main__":
    main()
