"""
Searchlight index refresh pipeline (AKS-scheduler friendly)
───────────────────────────────────────────────────────────
Runs the DLP refresh end to end, non-interactively, with proper exit codes so a
Kubernetes CronJob marks the job failed on any error:

    (optional) crawl  → re-discover DLP links
    scrape            → fetch page content       → searchlight_content.json
    index             → clean + chunk + embed + upload to Azure AI Search

Because DLPs are updated frequently, this is the single entrypoint a scheduler
invokes. Every step is idempotent; the index is reindexed in place (never
recreated) and the title-boost scoring profile is (re)applied on each run.

Configuration — all via environment variables (12-factor / container friendly):
    CRAWL_URL                 required only with --crawl (start URL to crawl)
    CRAWL_DEPTH               crawl depth, default 3
    SELENIUM_REMOTE_URL       point at a Selenium Grid instead of local Chrome
    INPUT_FILE                links file consumed by the scraper
    CRAWL_OUTPUT_FILE         where --crawl writes discovered links
    SEARCHLIGHT_CONTENT_FILE  scraped-content JSON (scrape output / index input)
    plus the usual Azure Search / OpenAI config read by app.config.Config

Usage:
    python -m app.MedicareCompanion.refresh_index            # scrape + index
    python -m app.MedicareCompanion.refresh_index --crawl    # crawl + scrape + index
    python -m app.MedicareCompanion.refresh_index --skip-scrape   # index existing content
    python -m app.MedicareCompanion.refresh_index --test     # scrape + dry-run index

Exit codes: 0 success, 1 runtime failure, 2 missing/invalid configuration.
"""

import argparse
import os
import sys

from app.MedicareCompanion.searchlight_scraper import ContentScraper
from app.MedicareCompanion import process_searchlight as indexer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _run_crawl():
    """Re-discover DLP links so newly added / removed pages are picked up."""
    from app.MedicareCompanion.searchlight_crawler import WebCrawler

    start_url = os.getenv("CRAWL_URL")
    if not start_url:
        print("ERROR: --crawl requires the CRAWL_URL environment variable.")
        sys.exit(2)
    try:
        depth = int(os.getenv("CRAWL_DEPTH", "3"))
    except ValueError:
        print("ERROR: CRAWL_DEPTH must be an integer.")
        sys.exit(2)

    output_file = os.getenv("CRAWL_OUTPUT_FILE",
                            os.path.join(BASE_DIR, "crawl_Searchlight_links.json"))
    print(f"\n[1/3] Crawling from {start_url} (depth {depth})...")
    crawler = WebCrawler(start_url, depth)
    crawler.crawl()
    crawler.save_index(filename=output_file)
    if not crawler.visited_urls:
        print("ERROR: crawl discovered no pages.")
        sys.exit(1)
    print(f"Crawl complete: {len(crawler.visited_urls)} pages -> {output_file}")


def _run_scrape(content_file):
    """Scrape the whitelisted DLP pages into the content JSON."""
    input_file = os.getenv("INPUT_FILE",
                           os.path.join(BASE_DIR, "crawl_Searchlight_links.json"))
    if not os.path.exists(input_file):
        print(f"ERROR: links file '{input_file}' not found; run with --crawl first.")
        sys.exit(1)

    print(f"\n[2/3] Scraping content from links in {input_file}...")
    scraper = ContentScraper(input_file)
    scraper.scrape_all()
    scraper.save_results(content_file)

    ok = sum(1 for v in scraper.scraped_content.values() if v.get("status") == "success")
    if ok == 0:
        print("ERROR: scrape produced no successful pages.")
        sys.exit(1)
    print(f"Scrape complete: {ok} pages -> {content_file}")


def _run_index(content_file, test_mode):
    """Clean, chunk, embed and upload the content to Azure AI Search (in place)."""
    print(f"\n[3/3] Indexing {content_file} "
          f"({'DRY RUN' if test_mode else 'live upload'})...")
    if not test_mode:
        if not indexer.index_exists(indexer.index_name):
            print(f"ERROR: index '{indexer.index_name}' does not exist; refusing to create it.")
            sys.exit(1)
        indexer.ensure_index_schema(indexer.index_name)
        indexer.ensure_scoring_profile(indexer.index_name)
        indexer.clear_index(indexer.index_name)

    data = indexer.process_searchlight_json(content_file)
    indexer.upload_to_search(data, test_mode=test_mode)


def main():
    parser = argparse.ArgumentParser(
        description="Refresh the Searchlight Azure AI Search index end to end."
    )
    parser.add_argument("--crawl", action="store_true",
                        help="Re-discover DLP links before scraping.")
    parser.add_argument("--skip-scrape", action="store_true",
                        help="Reuse the existing content file; run the index step only.")
    parser.add_argument("--test", action="store_true",
                        help="Dry-run the index step (no Azure writes).")
    args = parser.parse_args()

    content_file = os.path.join(BASE_DIR, "searchlight_content.json")

    try:
        if args.crawl:
            _run_crawl()
        if not args.skip_scrape:
            _run_scrape(content_file)
        _run_index(content_file, args.test)
    except SystemExit:
        raise
    except Exception as e:
        print(f"PIPELINE FAILED: {e}")
        sys.exit(1)

    print("\n\u2713 Pipeline completed successfully.")


if __name__ == "__main__":
    main()
