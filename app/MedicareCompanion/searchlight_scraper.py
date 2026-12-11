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
from urllib.parse import urlparse, urlunparse, unquote, urljoin


# ── Index whitelist ──────────────────────────────────────────────────────────
# Only scrape (and therefore index) Searchlight pages that are "at or below" one
# of the Contents-tab sections below.  Each base URL is interpreted as follows:
#   • ends with "/"                         → the whole folder subtree
#   • ends with a folder name (no .htm)     → that folder subtree (".../MBE" → ".../MBE/")
#   • a section landing page whose file stem
#     matches its parent folder name
#     (e.g. .../Overview_of_Medicare/Overview_of_Medicare.htm)
#                                           → the entire parent folder (all subheadings)
#   • any other .htm leaf page              → that exact page only (plus any children
#                                             under a same-named subfolder)
# WHITELIST_BASE_URLS = [
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Overview_of_Medicare/Overview_of_Medicare.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Medicare_101/Medicare_101.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Programs_and_Tools/MBE",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Programs_and_Tools/Attach_a_Document_to_MP_via_SFTP_Server.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Programs_and_Tools/MARx.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Programs_and_Tools/EMWS.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Programs_and_Tools/Workspace_Desktop_Operations_DLP.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Programs_and_Tools/PSP_CARS.htm",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Eligibility/",
#     "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight 3.0/mergedProjects/MPWeb/Universal_Processes/Universal_DLP_Comments.htm",
# ]


# def _canonical_path(url):
#     """Return a comparable path: decoded (%20→space), query/fragment stripped, lowercased."""
#     parsed = urlparse(url)
#     return unquote(parsed.path).casefold()


# def _build_whitelist(base_urls):
#     """Turn the base URLs into (exact pages, subtree prefixes) for matching."""
#     exact_pages = set()
#     subtree_prefixes = []

#     for base in base_urls:
#         cb = _canonical_path(base)

#         if cb.endswith("/"):
#             subtree_prefixes.append(cb)
#             continue

#         parent, _, last = cb.rpartition("/")

#         if "." not in last:
#             # Folder reference, e.g. ".../programs_and_tools/mbe"
#             exact_pages.add(cb)
#             subtree_prefixes.append(cb + "/")
#             continue

#         # A file (e.g. ".htm")
#         stem = last.rsplit(".", 1)[0]
#         parent_name = parent.rsplit("/", 1)[-1]

#         if stem == parent_name:
#             # Section landing page → include the entire parent folder (all subheadings)
#             subtree_prefixes.append(parent + "/")
#         else:
#             # Leaf page → that exact page (plus any children under a same-named subfolder)
#             exact_pages.add(cb)
#             subtree_prefixes.append(f"{parent}/{stem}/")

#     return exact_pages, subtree_prefixes


# _EXACT_PAGES, _SUBTREE_PREFIXES = _build_whitelist(WHITELIST_BASE_URLS)


# def is_whitelisted(url):
#     """True if url is at or below one of the WHITELIST_BASE_URLS sections."""
#     cu = _canonical_path(url)
#     if cu in _EXACT_PAGES:
#         return True
#     return any(cu.startswith(prefix) for prefix in _SUBTREE_PREFIXES)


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
                # Containerized/AKS runs point at a Selenium Grid instead of
                # installing Chrome inside the job pod.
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
        # Remove fragment (everything after #)
        normalized = urlunparse((
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            parsed.query,
            ''  # Remove fragment
        ))
        return normalized

    def _annotate_offpage_links(self, soup, page_url):
        """
        Mark anchors that navigate to ANOTHER Searchlight page so their
        destination survives text flattening, distinct from a same-page
        RoboHelp dropdown/expanding-text widget (e.g. "click here for
        enrollment forms" that opens a NEW page vs. one that just expands
        the current page in place).

        Dropdowns are already force-expanded into the DOM before this runs
        (see the "Handle dropdowns" step in scrape_page_content), and they
        almost always use `href="#"` or `javascript:...` since they don't
        navigate anywhere — those are left untouched here (their content is
        already inlined as plain text). A real off-page link has a resolvable
        href pointing to a DIFFERENT page; for those, the anchor's visible
        text is replaced with "<text> [Related link: <absolute url>]" so
        `soup.stripped_strings` keeps both the link text AND its destination
        in the extracted content, instead of silently dropping the href.
        """
        base = self.normalize_url(page_url)
        for a in soup.find_all('a', href=True):
            href = (a.get('href') or '').strip()
            if not href or href.startswith('#') or href.lower().startswith('javascript:'):
                continue
            resolved = urljoin(page_url, href)
            if self.normalize_url(resolved) == base:
                continue  # points back to this same page, not a real navigation
            link_text = a.get_text(" ", strip=True)
            marker = f"{link_text} [Related link: {resolved}]" if link_text else f"[Related link: {resolved}]"
            a.clear()
            a.append(marker)

    def load_links(self):
        """Load and deduplicate URLs from JSON file"""
        with open(self.links_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        # all_urls = list(data.keys())
        all_urls = []
        for item in data:
            all_urls.append(item["url"])
        
        # Deduplicate URLs
        unique_urls = {}
        for url in all_urls:
            normalized = self.normalize_url(url)
            if normalized not in unique_urls:
                unique_urls[normalized] = url  # Keep original for reference
        
        print(f"Total URLs in file: {len(all_urls)}")
        print(f"Unique URLs after deduplication: {len(unique_urls)}")
        print(f"Duplicates removed: {len(all_urls) - len(unique_urls)}\n")

        # Whitelist: keep only URLs at or below the allowed Contents-tab sections
        deduped = list(unique_urls.keys())
        # whitelisted = [u for u in deduped if is_whitelisted(u)]
        # print(f"Whitelist: kept {len(whitelisted)} of {len(deduped)} URLs "
        #       f"(filtered out {len(deduped) - len(whitelisted)})\n")

        # return whitelisted
        return deduped

    def scrape_page_content(self, url):
        """Scrape text content from a single URL"""
        try:
            print(f"Scraping: {url}")
            self.driver.get(url)
            
            # Wait for body to be present
            WebDriverWait(self.driver, 10).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            time.sleep(2)  # Wait for dynamic content

            # Handle dropdowns
            try:
                dropdowns = self.driver.find_elements(By.CSS_SELECTOR, "select, [role='listbox'], .dropdown")
                for dropdown in dropdowns:
                    try:
                        self.driver.execute_script("arguments[0].click();", dropdown)
                        time.sleep(1)
                    except:
                        continue
            except:
                pass

            # Get page source and parse
            html_content = self.driver.page_source
            soup = BeautifulSoup(html_content, 'html.parser')

            # Preserve off-page hyperlink destinations (e.g. "click here for
            # enrollment forms" that navigates elsewhere) before flattening to
            # plain text, so the reflection step can later see and follow them.
            self._annotate_offpage_links(soup, url)

            # Extract text content
            text_content = ' '.join([text for text in soup.stripped_strings])
            
            # Extract title
            title = soup.title.string if soup.title else ""
            
            return {
                'title': title,
                'text': text_content,
                'status': 'success'
            }
            
        except Exception as e:
            print(f"  Error: {str(e)}")
            return {
                'title': None,
                'text': None,
                'status': 'failed',
                'error': str(e)
            }

    def scrape_all(self):
        """Scrape content from all unique URLs"""
        urls = self.load_links()
        total = len(urls)
        
        print(f"Starting to scrape {total} unique URLs...\n")
        
        for idx, url in enumerate(urls, 1):
            print(f"[{idx}/{total}] ", end="")
            content = self.scrape_page_content(url)
            self.scraped_content[url] = content
            
            # Save progress every 10 URLs
            if idx % 10 == 0:
                self.save_progress(f"progress_backup_{idx}.json")
        
        self.driver.quit()
        print(f"\nCompleted scraping {total} URLs")

    def save_progress(self, filename):
        """Save progress to backup file"""
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(self.scraped_content, f, indent=2, ensure_ascii=False)
        print(f"  Progress saved to {filename}")

    def save_results(self, output_file):
        """Save final results to JSON file"""
        output_dir = os.path.dirname(output_file) or '.'
        os.makedirs(output_dir, exist_ok=True)
        
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(self.scraped_content, f, indent=2, ensure_ascii=False)
        
        # Summary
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
    input_file = os.getenv('INPUT_FILE', os.path.join(base_dir, 'manual_searchlight_links.json'))
    output_file = os.getenv('OUTPUT_FILE', os.path.join(base_dir, 'searchlight_content_09152026.json'))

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