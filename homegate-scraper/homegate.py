"""
This is an example web scraper for homegate.ch.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import re
import os
import json
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse
from typing import Dict, List
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from pathlib import Path
from loguru import logger as log

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass web scraping blocking
    "unblocker": True,
    "proxy_pool": "public_residential_pool",
    "render_js": True
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def parse_next_data(response: ScrapeApiResponse) -> Dict:
    """parse data from script tags"""
    selector = response.selector
    next_data = selector.xpath("//script[contains(text(),'window.__INITIAL_STATE__')]/text()").get()
    if not next_data:
        return
    next_data_json = json.loads(next_data.split("=", 1)[1].strip())

    return next_data_json


def parse_property_page(response: ScrapeApiResponse) -> Dict:
    """parse property page data from the pinia state"""
    selector = response.selector
    script_content = selector.xpath("//script[contains(., 'window.__PINIA_INITIAL_STATE__')]/text()").get()
    if not script_content:
        return None
    # parse the listing json from pinia state
    pattern = r'window\.__PINIA_INITIAL_STATE__\s*=\s*(\{.+\})\s*$'
    match = re.search(pattern, script_content, re.DOTALL)
    if match is not None:
        data = json.loads(match.group(1))
        listing = data["listing"]["listing"]
        return listing


async def scrape_properties(urls: List[str]) -> List[Dict]:
    """scrape listing data from homegate proeprty pages"""
    # add the property pages in a scraping list
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    properties = []
    # scrape all property pages concurrently
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if not isinstance(response, ScrapeApiResponse):
            continue
        try:
            data = parse_property_page(response)
            if data:
                properties.append(data)
            else:
                log.warning(f"expired or empty property page: {response.context['url']}")
        except Exception as e:
            log.warning(f"failed to parse property page {response.context['url']}: {e}")
    log.info(f"scraped {len(properties)} property listings")
    return properties


def page_url(url: str, name: str, page: int) -> str:
    """the search URL with its page query parameter set, the URL's other parameters kept"""
    parts = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != name]
    return urlunparse(parts._replace(query=urlencode(query + [(name, page)])))


async def scrape_search(url: str, scrape_all_pages: bool, max_scrape_pages: int = 10) -> List[Dict]:
    """scrape listing data from homegate search pages"""
    # scrape the first search page first
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, unblocker=True))
    log.info("scraping search page {}", url)
    data = parse_next_data(first_page)["resultList"]["search"]["fullSearch"]["result"]
    search_data = data["listings"]
    # get the number of maximum search pages available
    max_search_pages = data["pageCount"]
    if scrape_all_pages == False and max_scrape_pages < max_search_pages:
        total_pages = max_scrape_pages
    # scrape all available pages in the search if scrape_all_pages = True or max_pages > total_search_pages
    else:
        total_pages = max_search_pages
    log.info("scraping search {} pagination ({} more pages)", url, total_pages - 1)
    # add the remaining search pages in a scraping list
    other_pages = [
        ScrapeConfig(page_url(first_page.context["url"], "ep", page), unblocker=True)
        for page in range(2, total_pages + 1)
    ]
    # scrape the remaining search pages concurrently
    async for response in SCRAPFLY.concurrent_scrape(other_pages):
        if not isinstance(response, ScrapeApiResponse):
            continue
        try:
            data = parse_next_data(response)
            search_data.extend(data["resultList"]["search"]["fullSearch"]["result"]["listings"])
        except Exception as e:
            log.warning(f"failed to parse search page {response.context['url']}: {e}")
    log.info("scraped {} proprties from {}", len(search_data), url)
    return search_data
