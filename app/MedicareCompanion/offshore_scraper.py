"""
OFFSHORE Enrollment – Content Scraper
─────────────────────────────────────
Takes the crawled link index (crawl_offshore_links.json) produced by
offshore_crawler.py and scrapes the full text content of each unique page.
Output is saved to offshore_content.json.

Like the crawler, this uses a plain HTTP GET (no Selenium). The raw topic
.htm files already contain the full page content; rendering them with a browser
would additionally inject the entire site-directory navigation menu, polluting
every page's indexed text. Raw fetch keeps the content clean and is far faster.

Usage:
    python -m app.MedicareCompanion.offshore_scraper
    # or set env vars:
    #   INPUT_FILE  – crawled links file  (default: crawl_offshore_links.json)
    #   OUTPUT_FILE – scraped output      (default: offshore_content.json)
"""

import json
import os
import ssl
import urllib.request
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup


class OffshoreScraper:
    def __init__(self, links_file):
        self.links_file = links_file
        self.scraped_content = {}
        # Some internal hosts use self-signed certs; don't fail on that.
        self.ssl_ctx = ssl.create_default_context()
        self.ssl_ctx.check_hostname = False
        self.ssl_ctx.verify_mode = ssl.CERT_NONE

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
        """Scrape text content from a single URL via a plain HTTP GET."""
        try:
            print(f"Scraping: {url}")
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30, context=self.ssl_ctx) as resp:
                html_content = resp.read().decode("utf-8", "ignore")

            soup = BeautifulSoup(html_content, "html.parser")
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
                self.save_progress(f"offshore_progress_backup_{idx}.json")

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
    input_file = os.getenv("INPUT_FILE", os.path.join(script_dir, "crawl_offshore_links.json"))
    output_file = os.getenv("OUTPUT_FILE", os.path.join(script_dir, "offshore_content.json"))

    if not os.path.exists(input_file):
        print(f"Error: Input file '{input_file}' not found!")
        print("Run offshore_crawler.py first to generate the links file.")
        return

    print("=" * 60)
    print("OFFSHORE Enrollment – Content Scraper")
    print(f"Input:  {input_file}")
    print(f"Output: {output_file}")
    print("=" * 60 + "\n")

    scraper = OffshoreScraper(input_file)
    scraper.scrape_all()
    scraper.save_results(output_file)


if __name__ == "__main__":
    main()
