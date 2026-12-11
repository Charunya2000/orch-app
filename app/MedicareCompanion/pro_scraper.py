"""
PRO Knowledge Base – Content Scraper
─────────────────────────────────────
Takes the crawled link index (crawl_pro_links.json) produced by
pro_crawler.py and scrapes the full text content of each unique page.
Output is saved to pro_content.json.

Usage:
    python -m app.MedicareCompanion.pro_scraper
    # or set env vars:
    #   INPUT_FILE  – crawled links file  (default: crawl_pro_links.json)
    #   OUTPUT_FILE – scraped output      (default: pro_content.json)
"""

import json
import os
import time
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager


class PROScraper:
    def __init__(self, links_file):
        self.links_file = links_file
        self.scraped_content = {}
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

    def normalize_url(self, url):
        """Normalize URL by removing fragments"""
        parsed = urlparse(url)
        return urlunparse((
            parsed.scheme, parsed.netloc, parsed.path,
            parsed.params, parsed.query, ""
        ))

    def load_links(self):
        """Load and deduplicate URLs from JSON file"""
        with open(self.links_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        all_urls = list(data.keys())
        unique_urls = {}
        for url in all_urls:
            normalized = self.normalize_url(url)
            if normalized not in unique_urls:
                unique_urls[normalized] = url

        print(f"Total URLs in file: {len(all_urls)}")
        print(f"Unique URLs after deduplication: {len(unique_urls)}")
        print(f"Duplicates removed: {len(all_urls) - len(unique_urls)}\n")
        return list(unique_urls.keys())

    def scrape_page_content(self, url):
        """Scrape text content from a single URL"""
        try:
            print(f"Scraping: {url}")
            self.driver.get(url)
            WebDriverWait(self.driver, 10).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            time.sleep(2)

            # Expand dropdowns
            try:
                dropdowns = self.driver.find_elements(
                    By.CSS_SELECTOR, "select, [role='listbox'], .dropdown"
                )
                for dd in dropdowns:
                    try:
                        self.driver.execute_script("arguments[0].click();", dd)
                        time.sleep(1)
                    except Exception:
                        continue
            except Exception:
                pass

            html_content = self.driver.page_source
            soup = BeautifulSoup(html_content, "lxml")
            text_content = " ".join(soup.stripped_strings)
            title = soup.title.string if soup.title else ""

            return {"title": title, "text": text_content, "status": "success"}

        except Exception as e:
            print(f"  Error: {e}")
            return {"title": None, "text": None, "status": "failed", "error": str(e)}

    def scrape_all(self):
        """Scrape content from all unique URLs"""
        urls = self.load_links()
        total = len(urls)
        print(f"Starting to scrape {total} unique URLs...\n")

        for idx, url in enumerate(urls, 1):
            print(f"[{idx}/{total}] ", end="")
            content = self.scrape_page_content(url)
            self.scraped_content[url] = content

            if idx % 10 == 0:
                self.save_progress(f"pro_progress_backup_{idx}.json")

        self.driver.quit()
        print(f"\nCompleted scraping {total} URLs")

    def save_progress(self, filename):
        """Save progress to backup file"""
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(self.scraped_content, f, indent=2, ensure_ascii=False)
        print(f"  Progress saved to {filename}")

    def save_results(self, output_file):
        """Save final results to JSON file"""
        output_dir = os.path.dirname(output_file) or "."
        os.makedirs(output_dir, exist_ok=True)

        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(self.scraped_content, f, indent=2, ensure_ascii=False)

        successful = sum(1 for v in self.scraped_content.values() if v["status"] == "success")
        failed = sum(1 for v in self.scraped_content.values() if v["status"] == "failed")

        print(f"\n{'=' * 50}")
        print(f"Scraping Summary:")
        print(f"  Total URLs: {len(self.scraped_content)}")
        print(f"  Successful: {successful}")
        print(f"  Failed: {failed}")
        print(f"  Results saved to: {output_file}")
        print(f"{'=' * 50}")


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    input_file = os.getenv("INPUT_FILE", os.path.join(script_dir, "crawl_pro_links.json"))
    output_file = os.getenv("OUTPUT_FILE", os.path.join(script_dir, "pro_content.json"))

    if not os.path.exists(input_file):
        print(f"Error: Input file '{input_file}' not found!")
        print("Run pro_crawler.py first to generate the links file.")
        return

    print("=" * 60)
    print("PRO Knowledge Base – Content Scraper")
    print(f"Input:  {input_file}")
    print(f"Output: {output_file}")
    print("=" * 60 + "\n")

    scraper = PROScraper(input_file)
    scraper.scrape_all()
    scraper.save_results(output_file)


if __name__ == "__main__":
    main()
