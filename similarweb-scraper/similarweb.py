"""
This is an example web scraper for SimilarWeb.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import re
import os
import gzip
import json
import jmespath
import base64
from io import BytesIO
from parsel import Selector
from typing import Dict, List, Optional
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass bestbuy.com web scraping blocking
    "unblocker": True,
    # set the proxy country to US
    "country": "US",
    "render_js": True,
    "proxy_pool": "public_residential_pool"
}

def parse_hidden_data(response: ScrapeApiResponse) -> List[Dict]:
    """parse website insights from hidden script tags"""
    selector = response.selector
    script = selector.xpath("//script[contains(text(), 'window.__APP_DATA__')]/text()").get()
    if not script:
        raise ValueError(f"no window.__APP_DATA__ script found on {response.scrape_result['url']}")
    match = re.findall(r"(\{.*?)(?=window\.__APP_META__)", script, re.DOTALL)
    if not match:
        raise ValueError(f"couldn't extract window.__APP_DATA__ payload from {response.scrape_result['url']}")
    data = json.loads(match[0])
    return data


async def scrape_website(domains: List[str]) -> List[Dict]:
    """scrape website inights from website pages"""
    # define a list of similarweb URLs for website pages
    urls = [f"https://www.similarweb.com/website/{domain}/" for domain in domains]
    to_scrape = [
        ScrapeConfig(url, **BASE_CONFIG, wait_for_selector="//script[contains(text(), 'window.__APP_DATA__')]", rendering_wait=7000)
        for url in urls
    ]
    data = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        # a website similarweb has no data for is sent to its general /website/ page, which is not about that website
        if response.scrape_result["url"].split("#")[0].rstrip("/").endswith("/website"):
            log.error(f"skipping {response.config['url']}: similarweb.com has no page for this website")
            continue
        website_data = parse_hidden_data(response)["layout"]["data"]
        data.append(website_data)
    log.success(f"scraped {len(data)} website insights from similarweb website pages")
    return data


def parse_website_compare(response: ScrapeApiResponse, first_domain: str, second_domain: str) -> Dict:
    """parse website comparings inights between two domains"""

    def parse_domain_insights(data: Dict, second_domain: Optional[bool]=None) -> Dict:
        """parse each website data and add it to each domain"""
        data_key = data["layout"]["data"]
        if second_domain:
            data_key = data_key["compareCompetitor"] # the 2nd website compare key is nested
        parsed_data = jmespath.search(
            """{
            overview: overview,
            traffic: traffic,
            trafficSources: trafficSources,
            ranking: ranking,
            demographics: demographics,
            geography: geography
            }""",
            data_key
        )
        return parsed_data

    script_data = parse_hidden_data(response)
    if not script_data["layout"]["data"].get("compareCompetitor"):
        # similarweb serves compare pages for some website pairs only, the others are sent to the first website's page
        raise ValueError(
            f"similarweb.com has no compare page for {first_domain} vs {second_domain}: "
            f"it answered with {response.scrape_result['url']}"
        )
    data = {}
    data[first_domain] = parse_domain_insights(data=script_data)
    data[second_domain] = parse_domain_insights(data=script_data, second_domain=True)
    return data


async def scrape_website_compare(first_domain: str, second_domain: str) -> Dict:
    """parse website comparing data from similarweb comparing pages"""
    url = f"https://www.similarweb.com/website/{first_domain}/vs/{second_domain}/"
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(url, **BASE_CONFIG, wait_for_selector="//script[contains(text(), 'window.__APP_DATA__')]")
    )
    data = parse_website_compare(response, first_domain, second_domain)
    f"scraped comparing insights between {first_domain} and {second_domain}"
    log.success(f"scraped comparing insights between {first_domain} and {second_domain}")
    return data


def parse_sitemaps(response: ScrapeApiResponse) -> List[str]:
    """parse links for bestbuy sitemap"""
    content = response.scrape_result['content']

    if isinstance(content, BytesIO):
        content = content.read()

    # gzip-compressed sitemap, delivered as base64-encoded string or raw bytes
    if isinstance(content, (str, bytes)):
        try:
            raw_bytes = base64.b64decode(content) if isinstance(content, str) else content
            xml = gzip.decompress(raw_bytes).decode('utf-8')
        except Exception:
            # plain-text XML sitemap (not gzipped)
            xml = content.decode('utf-8') if isinstance(content, bytes) else content

    # an HTML page (challenge or error page) instead of the sitemap would silently parse to no urls
    if "<urlset" not in xml:
        raise ValueError(
            f"similarweb.com answered the sitemap request with {response.scrape_result.get('content_type')} "
            f"(HTTP {response.scrape_result.get('status_code')}) instead of a sitemap xml"
        )

    # sitemaps declare a default xmlns: parse as XML and select url/loc in that namespace
    selector = Selector(text=xml, type="xml")
    namespaces = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    data = []
    for url in selector.xpath("//sm:url/sm:loc/text()", namespaces=namespaces):
        data.append(url.get())
    return data


async def scrape_sitemaps(url: str) -> List[str]:
    """scrape link data from bestbuy sitemap"""
    promo_urls = None
    try:
        # plain requests get an HTML challenge page instead of the sitemap: the unblocker passes it
        response = await SCRAPFLY.async_scrape(
            ScrapeConfig(url, unblocker=True, proxy_pool="public_residential_pool", country="us")
        )
        promo_urls = parse_sitemaps(response)
        log.success(f"scraped {len(promo_urls)} urls from sitemaps")
    except Exception as e:
        log.info(f"couldnt' scrape sitemaps, request was blocked: {e}")
        pass
    return promo_urls


def parse_trending_data(response: ScrapeApiResponse) -> List[Dict]:
    """parse hidden trending JSON data from script tags"""
    selector = response.selector
    script = selector.xpath("//script[@id='dataset-json-ld']/text()").get()
    if not script:  # the page can come back without its data script (HTTP 200, empty body seen)
        raise ValueError(
            f"similarweb.com returned a top websites page without its data: {response.scrape_result['url']}"
        )
    json_data = json.loads(script)["mainEntity"]
    data = {}
    data["name"] = json_data["name"]
    data["url"] = response.scrape_result["url"]
    data["list"] = json_data["itemListElement"]
    return data


async def scrape_trendings(urls: List[str]) -> List[Dict]:
    """parse trending websites data"""
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    data = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        category_data = parse_trending_data(response)
        data.append(category_data)
    log.success(f"scraped {len(data)} trneding categories from similarweb")
    return data    