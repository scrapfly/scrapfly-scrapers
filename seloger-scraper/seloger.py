"""
This is an example web scraper for seloger.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import os
import json
import math
import re
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError
from typing import Dict, List, Optional
from pathlib import Path
from loguru import logger as log

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    "unblocker": True,
    "country": "fr",
    "proxy_pool": "public_residential_pool",
    "render_js": True,
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def _format_price_per_m2(value: float) -> str:
    """format a price per m² like the search cards used to show it: whole euros, "3\u202f916\xa0€/m²" """
    return f"{int(value + 0.5):,}".replace(",", "\u202f") + "\xa0€/m²"


def _compute_price_per_m2(listing: Dict) -> Optional[str]:
    """price / living space from the listing data, for listings whose data has no price per m²"""
    hard_facts = listing.get("hardFacts") or {}
    price = re.sub(r"[^\d,]", "", (hard_facts.get("price") or {}).get("value") or "").replace(",", ".")
    surface = next((f.get("splitValue") for f in hard_facts.get("facts") or [] if f.get("type") == "livingSpace"), None)
    if not price or not surface:
        return None
    return _format_price_per_m2(float(price) / float(surface.replace(",", ".")))


def parse_search(result: ScrapeApiResponse):
    """parse property listing data from seloger search pages"""
    # select the script tag from the HTML
    selector = result.selector
    # listing data embedded in the page as window["__UFRN_FETCHER__"]=JSON.parse("..."), keyed by listing id
    classifieds = {}
    fetcher_script = selector.xpath("//script[contains(text(), '__UFRN_FETCHER__')]/text()").get()
    if fetcher_script:
        fetcher_json = re.search(r'JSON\.parse\((".+")\)', fetcher_script, re.DOTALL).group(1)
        fetcher_data = json.loads(json.loads(fetcher_json))["data"]
        # the listing data is under "classified-serp-data" (earlier pages: "classified-serp-init-data" -> pageProps)
        serp_data = fetcher_data.get("classified-serp-data") or {}
        serp_init_data = fetcher_data.get("classified-serp-init-data") or {}
        classifieds = (
            serp_data.get("classifiedsData") or serp_init_data.get("pageProps", {}).get("classifiedsData") or {}
        )
    data = []
    for i in selector.xpath("//div[@data-testid='serp-core-classified-card-testid']"):
        # If the card doesn't have a main link, it's an empty placeholder, so we skip it.
        if not i.xpath(".//a[@data-testid='card-mfe-covering-link-testid']/@href").get():
            continue

        # the card no longer renders the price per m², read it from the listing data (card id: "classified-card-<id>")
        listing = classifieds.get(i.attrib.get("id", "").replace("classified-card-", ""), {})
        price_per_m2 = ((listing.get("hardFacts") or {}).get("price") or {}).get("additionalInformation")
        if price_per_m2 and "€/m²" in price_per_m2:
            # round "3\u202f915,66\xa0€/m²" to the format the cards used to show: "3\u202f916\xa0€/m²"
            price_per_m2 = _format_price_per_m2(
                float(price_per_m2.split("\xa0")[0].replace("\u202f", "").replace(",", "."))
            )
        else:
            # no price per m² in the data (a life annuity shows "et 1\u202f982\xa0€/mois" there): price / living space
            price_per_m2 = _compute_price_per_m2(listing)
        if not price_per_m2:
            # fallback to html parsing
            price_per_m2 = i.xpath(
                ".//div[contains(@data-testid, 'cardmfe-price')]//span[contains(text(),'m²')]/text()"
            ).get()

        price = i.xpath(".//div[contains(@data-testid, 'cardmfe-price')]/@aria-label").get()
        if price and re.fullmatch(r"\d+ €", price):
            # the card's price label changed from "350\u202f000 euros" to "350000 €": keep the earlier format
            price = f"{int(price[:-2]):,}".replace(",", "\u202f") + " euros"

        data.append(
            {
                "title": i.xpath(".//a[@data-testid='card-mfe-covering-link-testid']/@title").get(),
                "url": i.xpath(".//a[@data-testid='card-mfe-covering-link-testid']/@href").get(),
                # the card shows its pictures in a carousel and again as thumbnails: keep each one once, in page order
                "images": list(
                    dict.fromkeys(i.xpath(".//div[contains(@data-testid, 'cardmfe-picture')]//img/@src").getall())
                ),
                "price": price,
                "price_per_m2": price_per_m2,
                "property_facts": i.xpath(
                    ".//div[contains(@data-testid, 'keyfacts')]/div[text() != '·']/text()"
                ).getall(),
                "address": i.xpath(".//div[contains(@data-testid, 'address')]//text()").get(),
                "agency": i.xpath(
                    ".//div[contains(@data-testid, 'cardmfe-bottom')]/div//span[not(contains(text(), 'sur SeLoger Neuf'))]/text()"
                ).get(),
            }
        )

    # the heading starts with the result count: "5\u202f892 appartements à vendre – Bordeaux"
    # take only the first number (a heading can end with a postcode: "403 appartements à vendre – Pessac, 33600")
    title = result.selector.xpath("//h1[contains(@data-testid, 'serp-title')]/text()").get() or ""
    count = re.search(r"\d+(?:[\s\u202f.]\d{3})*", title)
    max_results = int(re.sub(r"\D", "", count.group())) if count else None
    return {"results": data, "max_results": max_results}


def parse_property_page(result: ScrapeApiResponse):
    """parse property data from the nextjs cache"""
    # select the script tag from the HTML
    script_tags = result.selector.css("body > script::text").getall()
    target_script = None
    for script_text in script_tags:
        if script_text and '["__UFRN_LIFECYCLE_SERVERREQUEST__"]' in script_text:
            target_script = script_text
            break

    if not target_script:
        raise ValueError("Could not find script tag containing '__UFRN_LIFECYCLE_SERVERREQUEST__'")
    pattern = r'window\["__UFRN_LIFECYCLE_SERVERREQUEST__"\]=JSON\.parse\("(.+)"\);?'

    match = re.search(pattern, script_text, re.DOTALL)
    if not match:
        raise ValueError("Could not extract JSON string from script tag")
    json_str_escaped = match.group(1)
    # unescape the JSON string; latin-1 with backslashreplace keeps non-ASCII text such as "pièces" intact
    # (utf-8 bytes read back by unicode_escape turned it into "piÃ¨ces")
    json_str = json_str_escaped.encode("latin-1", "backslashreplace").decode("unicode_escape")
    listing_data = json.loads(json_str)
    app_data = listing_data["app_cldp"]["data"]
    listing_data = app_data["classified"]
    if listing_data is None:
        # a 404 page has no classified, only an error object ({"code": 404, "status": "broken link"})
        error = app_data.get("error") or {}
        raise ValueError(
            f"seloger.com answered {error.get('code')} ({error.get('status')}) for {result.context['url']}"
            " instead of the listing data"
        )
    if "statusCode" in listing_data:
        # a listing that is gone has a status object ({"statusCode": 410, "message": "classified not available..."}) here
        raise ValueError(
            f"seloger.com answered {listing_data['statusCode']} ({listing_data.get('message')}) for {result.context['url']}"
            " instead of the listing data"
        )
    return listing_data


async def scrape_search(
    url: str,
    max_pages: int = 10,
) -> List[Dict]:
    """
    scrape seloger search pages, which supports pagination by adding a LISTING-LISTpg parameter at the end of the URL
    https://www.seloger.com/classified-search?distributionTypes=Buy&estateTypes=Apartment&locations=AD08FR13100&page=page_number
    """
    log.info("scraping search page {}", url)
    # scrape the first page first
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    search_page_result = parse_search(first_page)
    # extract the property listing data
    search_data = search_page_result["results"]
    if search_page_result["max_results"] is None:
        raise ValueError(f"seloger.com returned a search page without a result count in its heading: {url}")
    # get the max search pages number: 30 results per page, the last page can be partial
    total_search_pages = math.ceil(search_page_result["max_results"] / 30)
    # never more than the last page the pagination links to ("à la page 14")
    page_links = first_page.selector.xpath("//button[starts-with(@aria-label, 'à la page')]/@aria-label").re(r"\d+")
    if page_links:
        total_search_pages = min(total_search_pages, max(int(page) for page in page_links))
    # get the number of pages to scrape
    if max_pages and max_pages <= total_search_pages:
        total_search_pages = max_pages

    log.info("scraping search {} pagination ({} more pages)", url, total_search_pages - 1)
    # add the ramaining pages in a scraping list
    _other_pages = [
        ScrapeConfig(first_page.context["url"] + f"&page={page}", **BASE_CONFIG)
        for page in range(2, total_search_pages + 1)
    ]
    # scrape the remaining pages concurrently
    async for result in SCRAPFLY.concurrent_scrape(_other_pages):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        page_data = parse_search(result)["results"]
        search_data.extend(page_data)
    log.info("scraped {} proprties from {}", len(search_data), url)
    return search_data


async def scrape_property(urls: List[str]) -> List[Dict]:
    """scrape seloger property pages"""
    data = []
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    async for result in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        property_data = parse_property_page(result)
        data.append(property_data)
    log.success(f"scraped {len(data)} properties from Seloger property pages")
    return data
