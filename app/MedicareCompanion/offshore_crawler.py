"""
OFFSHORE Enrollment – Link Crawler
──────────────────────────────────
Special-case crawler for the OFFSHORE index.

IMPORTANT — why this does NOT use Selenium:
    These Searchlight/MadCap "frameless" pages inject the entire left-hand
    site-directory menu (Home, START_PAGE, First_Topic, every section of the
    whole site) via JavaScript at render time. That injected menu is the ENTIRE
    site directory, not part of this page's content. A JS-rendering crawler
    therefore "sees" links to the whole site and crawls everything.

    The RAW topic .htm file contains only the real content links, so we fetch
    the raw HTML with a plain HTTP GET (no browser, no JS) and take exactly the
    links that appear in this page's own content.

Scope: the start page plus the same-host content pages it links to.
URL fragments (#...) are stripped so anchor / "jump to section" links collapse
to their underlying page.

Usage:
    python -m app.MedicareCompanion.offshore_crawler
    # or override via env vars:
    #   CRAWL_URL    – start URL      (default: OFFSHORE_START_URL below)
    #   CRAWL_DEPTH  – max link hops  (default: 1 = this page's links only)
    #   OUTPUT_FILE  – crawled links  (default: crawl_offshore_links.json)
"""

import json
import os
import ssl
import urllib.request
from collections import defaultdict
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

# The single OFFSHORE Enrollment Process page the crawl starts from.
OFFSHORE_START_URL = (
    "http://10.15.42.90:8080/SL2/SL2/server/test1/projects_frameless/"
    "Searchlight%203.0/mergedProjects/MPWeb/Eligibility/Enrollment/"
    "OFFSHORE_Enrollment_Process_-_PEP.htm"
)

# Only crawl real pages, not binary/asset links.
SKIP_SUFFIXES = (".pdf", ".xlsx", ".xls", ".doc", ".docx", ".png", ".jpg",
                 ".jpeg", ".gif", ".zip", ".hts")


class OffshoreCrawler:
    def __init__(self, start_url, max_depth=1):
        self.start_url = self.normalize_url(start_url)
        self.max_depth = max_depth
        self.visited_urls = set()
        self.url_index = defaultdict(dict)
        # Some internal hosts use self-signed certs; don't fail on that.
        self.ssl_ctx = ssl.create_default_context()
        self.ssl_ctx.check_hostname = False
        self.ssl_ctx.verify_mode = ssl.CERT_NONE

    @staticmethod
    def normalize_url(url):
        """Drop the #fragment so anchor links collapse to their real page."""
        parsed = urlparse(url)
        return urlunparse((
            parsed.scheme, parsed.netloc, parsed.path,
            parsed.params, parsed.query, ""
        ))

    def is_valid_url(self, url):
        """Same host as the start page, http(s), and not a binary asset."""
        try:
            parsed_start = urlparse(self.start_url)
            parsed_url = urlparse(url)
            if parsed_url.netloc != parsed_start.netloc:
                return False
            if parsed_url.scheme not in ("http", "https"):
                return False
            if parsed_url.path.lower().endswith(SKIP_SUFFIXES):
                return False
            return True
        except Exception:
            return False

    def fetch_html(self, url):
        """Fetch raw HTML with a plain HTTP GET (no JavaScript)."""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30, context=self.ssl_ctx) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception as e:
            print(f"  Error fetching {url}: {e}")
            return None

    def extract_content(self, url, depth=0):
        """Extract content and the page's own links, up to max_depth."""
        if depth > self.max_depth or url in self.visited_urls or not self.is_valid_url(url):
            return

        print(f"Crawling: {url} (Depth: {depth})")
        self.visited_urls.add(url)

        html_content = self.fetch_html(url)
        if not html_content:
            # Still record the URL so the scraper can retry it later.
            self.url_index[url] = {"title": url, "text": "", "links": [], "depth": depth}
            return

        soup = BeautifulSoup(html_content, "html.parser")
        text_content = " ".join(soup.stripped_strings)

        links = []
        seen_on_page = set()
        for a_tag in soup.find_all("a", href=True):
            href = a_tag.get("href")
            full_url = self.normalize_url(urljoin(url, href))
            # Skip self-links (anchors on the current page) and duplicates.
            if full_url == url or full_url in seen_on_page:
                continue
            if self.is_valid_url(full_url):
                seen_on_page.add(full_url)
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

    def save_index(self, filename="crawl_offshore_links.json"):
        """Save the crawled index to a JSON file"""
        output_dir = os.path.dirname(filename) or "."
        os.makedirs(output_dir, exist_ok=True)
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(self.url_index, f, indent=2, ensure_ascii=False)


def main():
    start_url = os.getenv("CRAWL_URL") or OFFSHORE_START_URL
    max_depth = int(os.getenv("CRAWL_DEPTH", "1"))

    script_dir = os.path.dirname(os.path.abspath(__file__))
    output_file = os.getenv(
        "OUTPUT_FILE", os.path.join(script_dir, "crawl_offshore_links.json")
    )

    print("=" * 60)
    print("OFFSHORE Enrollment – Link Crawler")
    print(f"Start URL: {start_url}")
    print(f"Max Depth: {max_depth}")
    print("=" * 60 + "\n")

    crawler = OffshoreCrawler(start_url, max_depth)
    crawler.crawl()
    crawler.save_index(filename=output_file)

    print("\nCrawling completed!")
    print(f"Total pages crawled: {len(crawler.visited_urls)}")
    print(f"Results saved to {output_file}")


if __name__ == "__main__":
    main()
