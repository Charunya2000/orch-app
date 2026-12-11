import json
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from bs4 import BeautifulSoup
import time
import os
import sys
from urllib.parse import urlparse, urlunparse, unquote


# ── Scope: only the topic content, nothing outside it ────────────────────────
TOPIC_SELECTOR = "#rh-topic"          # RH-LAYOUT-CENTERPANEL-topic-box

# Chrome inside the topic box that is not real content
NOISE_SELECTORS = [
    "#navbar",
    ".breadcrumbs",
    "script",
    "style",
    "noscript",
    "hr",
    "img",
]

# Boilerplate lines that appear on every topic page
NOISE_TEXT = (
    "have a suggestion or update? let us know!",
    "medicare membership administration",
    "csc net",
    "medicare policies & procedures",
    "kaiser permanente",
)

# JS that force-expands every RoboHelp DropSpot / popup inside the topic box so
# the hidden tables are present in the DOM text before we parse.
EXPAND_JS = r"""
const root = document.querySelector(arguments[0]);
if (!root) { return 0; }
let n = 0;

// Prevent RoboHelp drop spot anchors from navigating the page to '#'.
root.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
}, true);

// 1. Click every collapsed dropspot / expandable widget.
root.querySelectorAll(
  'a.dropspot, [data-rhwidget="DropSpot"], [data-rhwidget="ExpandingText"], ' +
  '[data-rhwidget="Glossary"], .dropspot, .expandspot, [role="button"][aria-expanded="false"]'
).forEach(el => {
  try {
    if (el.getAttribute('aria-expanded') !== 'true') { el.click(); n++; }
  } catch (e) {}
});

// 2. Belt-and-braces: unhide every popup/droptext container regardless of state.
root.querySelectorAll('[data-targetname], .droptext, .dropcontent, .expandtext')
  .forEach(el => {
    el.style.display = 'block';
    el.hidden = false;
    el.classList.remove('frameless-hide');
    el.removeAttribute('hidden');
    n++;
  });

// 3. Make sure any still-hidden descendant is visible.
root.querySelectorAll('[hidden], [style*="display: none"], [style*="display:none"]')
  .forEach(el => {
    if (el.hasAttribute('data-close-text')) { return; }  // duplicate label text
    el.hidden = false;
    el.removeAttribute('hidden');
    el.style.display = '';
  });

return n;
"""


class ContentScraper:
    def __init__(self, links_file):
        self.links_file = links_file
        self.scraped_content = {}
        self.setup_selenium()

    def setup_selenium(self):
        """Setup Selenium WebDriver with Chrome for cloud deployment"""
        chrome_options = Options()
        chrome_options.add_argument("--headless")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-blink-features=AutomationControlled")
        chrome_options.add_argument("--window-size=1920,1080")
        chrome_options.add_argument("--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
        chrome_options.add_argument("--disable-extensions")
        chrome_options.add_argument("--disable-software-rasterizer")

        try:
            remote_url = os.getenv("SELENIUM_REMOTE_URL")
            if remote_url:
                self.driver = webdriver.Remote(command_executor=remote_url, options=chrome_options)
            else:
                self.driver = webdriver.Chrome(
                    service=Service(ChromeDriverManager().install()),
                    options=chrome_options
                )
            self.driver.set_page_load_timeout(30)
        except Exception as e:
            print(f"Error setting up Chrome driver: {str(e)}")
            raise

    def normalize_url(self, url):
        """Normalize URL by removing fragments and standardizing format"""
        parsed = urlparse(url)
        return urlunparse((
            parsed.scheme, parsed.netloc, parsed.path,
            parsed.params, parsed.query, ''
        ))

    def load_links(self):
        """Load and deduplicate URLs from JSON file"""
        with open(self.links_file, 'r', encoding='utf-8') as f:
            data = json.load(f)

        all_urls = [item["url"] for item in data]

        unique_urls = {}
        for url in all_urls:
            normalized = self.normalize_url(url)
            if normalized not in unique_urls:
                unique_urls[normalized] = url

        print(f"Total URLs in file: {len(all_urls)}")
        print(f"Unique URLs after deduplication: {len(unique_urls)}")
        print(f"Duplicates removed: {len(all_urls) - len(unique_urls)}\n")

        return list(unique_urls.keys())

    # ── Expansion ────────────────────────────────────────────────────────────
    def expand_all_dropdowns(self, max_passes=3):
        """Click/force-open every DropSpot popup inside the topic box.

        Runs multiple passes because expanding one widget can reveal nested ones.
        """
        for _ in range(max_passes):
            try:
                changed = self.driver.execute_script(EXPAND_JS, TOPIC_SELECTOR)
            except Exception:
                break
            time.sleep(0.4)
            if not changed:
                break

        # Native <select> elements inside the topic box only
        try:
            for sel in self.driver.find_elements(By.CSS_SELECTOR, f"{TOPIC_SELECTOR} select"):
                try:
                    self.driver.execute_script("arguments[0].click();", sel)
                except Exception:
                    continue
        except Exception:
            pass

    # ── Extraction ───────────────────────────────────────────────────────────
    @staticmethod
    def _table_to_text(table):
        """Render a table as pipe-delimited rows so structure survives in JSON."""
        lines = []
        for row in table.find_all("tr"):
            cells = [" ".join(c.get_text(" ", strip=True).split())
                     for c in row.find_all(["th", "td"])]
            if any(cells):
                lines.append(" | ".join(cells))
        return "\n".join(lines)

    def extract_topic(self, html):
        """Return (heading, text) using ONLY the #rh-topic subtree."""
        soup = BeautifulSoup(html, "html.parser")
        topic = soup.select_one(TOPIC_SELECTOR)
        if topic is None:
            return None, None

        # Work on a detached copy so nothing outside the topic box can leak in
        topic = BeautifulSoup(str(topic), "html.parser")

        for sel in NOISE_SELECTORS:
            for tag in topic.select(sel):
                tag.decompose()

        # Drop the duplicated "close" label of each dropspot
        for tag in topic.select('[data-close-text="true"]'):
            tag.decompose()

        heading = None
        h1 = topic.find(["h1", "h2"])
        if h1:
            heading = h1.get_text(" ", strip=True)

        # Replace tables with a structured text placeholder before flattening
        for table in topic.find_all("table"):
            table.replace_with(BeautifulSoup(
                f"<p>{self._table_to_text(table)}</p>", "html.parser"))

        blocks = []
        for el in topic.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td"]):
            # skip nodes whose text is already captured by a parent li/td
            if el.name in ("p",) and el.find_parent(["li", "td"]):
                continue
            txt = " ".join(el.get_text(" ", strip=True).split())
            if not txt or txt in ("\xa0",):
                continue
            if txt.casefold() in NOISE_TEXT:
                continue
            blocks.append(txt)

        # de-dupe consecutive repeats (title appears in navbar + header)
        cleaned = []
        for b in blocks:
            if not cleaned or cleaned[-1] != b:
                cleaned.append(b)

        return heading, "\n".join(cleaned)

    def scrape_page_content(self, url):
        """Scrape text content from a single URL, scoped to #rh-topic"""
        try:
            print(f"Scraping: {url}")
            self.driver.get(url)

            # Wait for the topic box itself, not just <body>
            WebDriverWait(self.driver, 20).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, TOPIC_SELECTOR))
            )
            # Wait until it actually has rendered content
            WebDriverWait(self.driver, 20).until(
                lambda d: len(d.find_element(By.CSS_SELECTOR, TOPIC_SELECTOR)
                               .get_attribute("innerHTML")) > 200
            )
            time.sleep(1)

            self.expand_all_dropdowns()

            heading, text = self.extract_topic(self.driver.page_source)

            if not text:
                return {'title': None, 'heading': None, 'text': None,
                        'status': 'failed', 'error': 'topic box empty or missing'}

            soup_title = BeautifulSoup(self.driver.page_source, 'html.parser').title
            title = soup_title.string.strip() if soup_title and soup_title.string else (heading or "")

            return {
                'title': title,
                'heading': heading,
                'text': text,
                'status': 'success'
            }

        except Exception as e:
            print(f"  Error: {str(e)}")
            return {'title': None, 'heading': None, 'text': None,
                    'status': 'failed', 'error': str(e)}

    def scrape_all(self):
        urls = self.load_links()
        total = len(urls)
        print(f"Starting to scrape {total} unique URLs...\n")

        for idx, url in enumerate(urls, 1):
            print(f"[{idx}/{total}] ", end="")
            self.scraped_content[url] = self.scrape_page_content(url)
            if idx % 10 == 0:
                self.save_progress(f"progress_backup_{idx}.json")

        self.driver.quit()
        print(f"\nCompleted scraping {total} URLs")

    def save_progress(self, filename):
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(self.scraped_content, f, indent=2, ensure_ascii=False)
        print(f"  Progress saved to {filename}")

    def save_results(self, output_file):
        output_dir = os.path.dirname(output_file) or '.'
        os.makedirs(output_dir, exist_ok=True)

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(self.scraped_content, f, indent=2, ensure_ascii=False)

        successful = sum(1 for v in self.scraped_content.values() if v['status'] == 'success')
        failed = sum(1 for v in self.scraped_content.values() if v['status'] == 'failed')

        print(f"\n{'='*50}")
        print(f"Scraping Summary:")
        print(f"  Total URLs: {len(self.scraped_content)}")
        print(f"  Successful: {successful}")
        print(f"  Failed: {failed}")
        print(f"  Results saved to: {output_file}")
        print(f"{'='*50}")


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    input_file = os.getenv('INPUT_FILE', os.path.join(base_dir, 'pep_searchlight.json'))
    output_file = os.getenv('OUTPUT_FILE', os.path.join(base_dir, 'searchlight_content_09162026_pep.json'))

    if not os.path.exists(input_file):
        print(f"Error: Input file '{input_file}' not found!")
        sys.exit(1)

    scraper = ContentScraper(input_file)
    scraper.scrape_all()
    scraper.save_results(output_file)

    successful = sum(1 for v in scraper.scraped_content.values()
                     if v.get('status') == 'success')
    if successful == 0:
        print("Error: no pages were scraped successfully.")
        sys.exit(1)


if __name__ == "__main__":
    main()
