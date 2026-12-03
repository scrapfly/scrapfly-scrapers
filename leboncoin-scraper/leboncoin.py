"""
This is an example web scraper for leboncoin.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import os
import json
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError
from typing import Dict, List
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from pathlib import Path
from loguru import logger as log

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    "unblocker": True,
    "country": "fr",
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def parse_search(result: ScrapeApiResponse):
    """parse search result data from nextjs cache"""
    # select the __NEXT_DATA__ script from the HTML
    next_data = result.selector.css("script[id='__NEXT_DATA__']::text").get()
    # extract ads listing data from the search page
    search_data = json.loads(next_data)["props"]["pageProps"]["searchData"]
    if search_data.get("total") == 0:  # a search without results has no ads list
        return []
    ads_data = search_data["ads"]
    return ads_data


def _max_search_pages(result: ScrapeApiResponse):
    """get the number of max pages in the search"""
    next_data = result.selector.css("script[id='__NEXT_DATA__']::text").get()
    # extract the total pages number
    max_search_pages = json.loads(next_data)["props"]["pageProps"]["searchData"]["max_pages"]
    return max_search_pages


def parse_ad(result: ScrapeApiResponse):
    """parse ad data from nextjs cache"""
    next_data = result.selector.css("script[id='__NEXT_DATA__']::text").get()
    # extract ad data from the ad page
    ad_data = json.loads(next_data)["props"]["pageProps"]["ad"]
    return ad_data


def page_url(url: str, page: int) -> str:
    """url with its page parameter set to page, the other parameters kept"""
    parsed = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "page"]
    return urlunparse(parsed._replace(query=urlencode(query + [("page", page)])))


async def scrape_search(
    url: str, scrape_all_pages: bool, max_pages: int = 10
) -> List[Dict]:
    """scrape leboncoin search"""
    log.info("scraping search {}", url)
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    search_data = parse_search(first_page)
    total_search_pages = _max_search_pages(first_page)
    # scrape a specfic amount of search pages
    if scrape_all_pages == False and max_pages < total_search_pages:
        total_pages = max_pages
    # scrape all available pages in the search if scrape_all_pages = True or max_pages > total_search_pages
    else:
        total_pages = total_search_pages
    log.info("scraping search {} pagination ({} more pages)", url, total_pages - 1)
    # add the ramaining pages in a scraping list
    _other_pages = [
        ScrapeConfig(page_url(first_page.context['url'], page), **BASE_CONFIG)
        for page in range(2, total_pages + 1)
    ]
    # scrape the remaining pages concurrently
    async for result in SCRAPFLY.concurrent_scrape(_other_pages):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        ads_data = parse_search(result)
        # later pages can list ads that an earlier page already had: keep each ad once
        seen = {ad.get("list_id") for ad in search_data}
        search_data.extend(ad for ad in ads_data if ad.get("list_id") not in seen)
    log.info("scraped {} ads from {}", len(search_data), url)
    return search_data


async def scrape_ad(url: str, _retries: int = 0) -> Dict:
    """scrape ad page"""
    log.info("scraping ad {}", url)
    ad_data = None
    try:
        result = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
        ad_data = parse_ad(result)
    except:
        if _retries < 2:
            # requests get blocked and redirected to homepage
            log.debug("retrying failed request")
            # the retried ad is the result, not the empty first try
            ad_data = await scrape_ad(url, _retries=_retries + 1)
        else:
            return None
    return ad_data
