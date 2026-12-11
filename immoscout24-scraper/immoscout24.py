"""
This is an example web scraper for immoscout24.ch.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import os
import json
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError
from typing import Dict, List
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from pathlib import Path
from loguru import logger as log

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass web scraping blocking
    "unblocker": True,
    "proxy_pool": "public_residential_pool",
    "rendering_wait": 5000,
    "render_js": True,
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def parse_next_data(response: ScrapeApiResponse) -> Dict:
    """parse listing data from script tags"""
    selector = response.selector
    # The '.' checks the entire string content of the tag, not just the immediate text node.
    script_content = selector.xpath("//script[contains(., 'window.__INITIAL_STATE__')]/text()").get()
    if not script_content:
        log.warning(f"Could not find __INITIAL_STATE__ on page: {response.context['url']}")
        return None
    try:
        start = script_content.find("{")
        end = script_content.rfind("}") + 1
        if start == -1 or end == 0:
            log.warning(f"Could not extract JSON object from script on: {response.context['url']}")
            return None
        json_str = script_content[start:end]
        # Replace JavaScript's 'undefined' with a valid JSON 'null'
        json_str = json_str.replace("undefined", "null")
        return json.loads(json_str)
    except (json.JSONDecodeError, TypeError) as e:
        log.error(f"Error parsing JSON from {response.context['url']}: {e}")
        return None


def parse_property_page(response: ScrapeApiResponse) -> Dict:
    """parse property page data from the nextjs cache"""
    selector = response.selector
    script_content = selector.xpath("//script[contains(., 'window.__PINIA_INITIAL_STATE__')]/text()").get()
    # extract the JSON using bracket matching
    idx = script_content.find("window.__PINIA_INITIAL_STATE__")
    start = script_content.find("{", idx)    
    depth = 0
    end = start
    for i, ch in enumerate(script_content[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    json_str = script_content[start:end].replace("undefined", "null")
    data = json.loads(json_str)
    return data["listing"]["listing"]



async def scrape_properties(urls: List[str]) -> List[Dict]:
    """scrape listing data from immoscout24 proeprty pages"""
    # add the property pages in a scraping list
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    properties = []
    # scrape all property pages concurrently
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        # handle expired property pages
        try:
            properties.append(parse_property_page(response))
        except Exception as e:
            log.info("expired property page: {}", e)
            pass
    log.info(f"scraped {len(properties)} property listings")
    return properties


def page_url(url: str, name: str, page: int) -> str:
    """the search URL with its page query parameter set, the URL's other parameters kept"""
    parts = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != name]
    return urlunparse(parts._replace(query=urlencode(query + [(name, page)])))


async def scrape_search(url: str, scrape_all_pages: bool, max_scrape_pages: int = 10) -> List[Dict]:
    """scrape listing data from immoscout24 search pages"""
    # scrape the first search page first
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    log.info("scraping search page {}", url)
    data = parse_next_data(first_page)["resultList"]["search"]["fullSearch"]["result"]
    search_data = data["listings"]
    # get the number of maximum search pages available ("resultCount" is the number of listings, not pages)
    max_search_pages = data.get("pageCount") or data["resultCount"]
    # scrape all available pages in the search if scrape_all_pages = True or max_pages > total_search_pages
    if scrape_all_pages == False and max_scrape_pages < max_search_pages:
        total_pages = max_scrape_pages
    else:
        total_pages = max_search_pages
    log.info("scraping search {} pagination ({} more pages)", url, total_pages - 1)
    # add the remaining search pages in a scraping list
    other_pages = [
        ScrapeConfig(page_url(first_page.context["url"], "pn", page), **BASE_CONFIG)
        for page in range(2, total_pages + 1)
    ]
    # scrape the remaining search pages concurrently
    async for response in SCRAPFLY.concurrent_scrape(other_pages):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        data = parse_next_data(response)
        search_data.extend(data["resultList"]["search"]["fullSearch"]["result"]["listings"])
    log.info("scraped {} proprties from {}", len(search_data), url)
    return search_data
