import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from urllib.parse import urljoin, urlparse
import time
import json
import os
import sys
from collections import defaultdict

class WebCrawler:
    def __init__(self, start_url, max_depth=4):
        self.start_url = start_url
        self.max_depth = max_depth
        self.visited_urls = set()
        self.url_index = defaultdict(dict)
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
        
        # For Azure/cloud deployments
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

    def is_valid_url(self, url):
        """Check if URL is valid and belongs to the same domain"""
        try:
            parsed_start = urlparse(self.start_url)
            parsed_url = urlparse(url)
            return (
                parsed_url.netloc == parsed_start.netloc
                and parsed_url.scheme in ['http', 'https']
            )
        except:
            return False

    def get_dynamic_content(self, url):
        """Get page content using Selenium for JavaScript-rendered content"""
        try:
            self.driver.get(url)
            
            # Wait for body to be present
            WebDriverWait(self.driver, 10).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
            
            # Additional wait for dynamic content
            time.sleep(2)

            # Handle dropdowns
            dropdowns = self.driver.find_elements(By.CSS_SELECTOR, "select, [role='listbox'], .dropdown")
            for dropdown in dropdowns:
                try:
                    self.driver.execute_script("arguments[0].click();", dropdown)
                    time.sleep(1)
                except Exception as e:
                    print(f"Could not interact with dropdown: {str(e)}")
                    continue

            return self.driver.page_source
        except Exception as e:
            print(f"Error loading dynamic content for {url}: {str(e)}")
            return None

    def extract_content(self, url, depth=0):
        """Extract content from a URL including text and links"""
        if depth > self.max_depth or url in self.visited_urls or not self.is_valid_url(url):
            return

        print(f"Crawling: {url} (Depth: {depth})")
        self.visited_urls.add(url)

        html_content = self.get_dynamic_content(url)
        if not html_content:
            return

        soup = BeautifulSoup(html_content, 'html.parser')

        # Extract text content
        text_content = ' '.join([text for text in soup.stripped_strings])

        # Extract links
        links = []
        for a_tag in soup.find_all('a', href=True):
            href = a_tag.get('href')
            full_url = urljoin(url, href)
            if self.is_valid_url(full_url):
                links.append({
                    'text': a_tag.get_text(strip=True),
                    'url': full_url
                })

        # Store in index
        self.url_index[url] = {
            'title': soup.title.string if soup.title else url,
            'text': text_content,
            'links': links,
            'depth': depth
        }

        # Recursively crawl linked pages
        for link in links:
            self.extract_content(link['url'], depth + 1)

    def crawl(self):
        """Start the crawling process"""
        try:
            self.extract_content(self.start_url)
        except Exception as e:
            print(f"Crawling error: {str(e)}")
        finally:
            if hasattr(self, 'driver'):
                self.driver.quit()

    def save_index(self, filename='crawl_LCD.json'):
        """Save the crawled index to a JSON file"""
        output_dir = os.path.dirname(filename) or '.'
        os.makedirs(output_dir, exist_ok=True)
        
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(self.url_index, f, indent=2, ensure_ascii=False)

def main():
    # Non-interactive: configuration comes from environment variables so this
    # can run unattended under an AKS CronJob (no stdin prompts).
    start_url = os.getenv('CRAWL_URL')
    # start_url = "http://10.15.4.23:8080/SL2/SL2/server/general/projects_frameless/Searchlight%203.0/mergedProjects/MPWeb/Eligibility"
    if not start_url:
        print("Error: CRAWL_URL environment variable is required (non-interactive run).")
        sys.exit(2)

    try:
        max_depth = int(os.getenv('CRAWL_DEPTH', '3'))
    except ValueError:
        print("Error: CRAWL_DEPTH must be an integer.")
        sys.exit(2)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    output_file = os.getenv('OUTPUT_FILE', os.path.join(base_dir, 'crawl_LCD.json'))

    crawler = WebCrawler(start_url, max_depth)
    crawler.crawl()
    crawler.save_index(filename=output_file)

    print(f"\nCrawling completed!")
    print(f"Total pages crawled: {len(crawler.visited_urls)}")
    print(f"Results saved to {output_file}")

    if not crawler.visited_urls:
        print("Error: no pages were crawled.")
        sys.exit(1)

if __name__ == "__main__":
    main()