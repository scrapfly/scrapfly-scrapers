"""
This is an example web scraper for zoopla.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
from pathlib import Path
from loguru import logger as log
from urllib.parse import urlparse
from typing import List, Dict, Literal, TypedDict, Optional

from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {"unblocker": True, "country": "GB"}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


class PropertyResult(TypedDict):
    """type hint of what the scraped property would look like"""

    listing_id: str
    title: str
    description: str
    url: str
    price: str
    photos: List[dict]
    agency: Dict[str, str]
    features: List[str]
    floor_plan: List[dict]
    nearby: List[dict]
    coordinates: dict
    photos: List[dict]
    details: dict
    agency: dict


def parse_property(response: ScrapeApiResponse) -> Optional[PropertyResult]:
    """refine property data using JMESPath"""
    selector = response.selector
    url = selector.xpath("//meta[@property='og:url']/@content").get()
    if selector.xpath("//*[@data-testid='regular-listings']"):
        raise ValueError("Zoopla returned search results instead of the requested property listing")
    if not url or "/details/" not in urlparse(url).path:
        raise ValueError("Zoopla returned a page without property details")
    price = selector.xpath("//p[contains(text(),'£')]/text()").get()
    # only the "2 beds" / "1 bath" / "1 reception" lines: a studio has no beds line and the first text
    # mentioning "bed" was then a description paragraph
    receptions = selector.xpath(r"//p[re:test(normalize-space(text()), '^\d+ receptions?$')]/text()").get()
    baths = selector.xpath(r"//p[re:test(normalize-space(text()), '^\d+ baths?$')]/text()").get()
    beds = selector.xpath(r"//p[re:test(normalize-space(text()), '^\d+ beds?$')]/text()").get()
    gmap_source = selector.xpath("(//section[@aria-labelledby='local-area']//picture/source/@srcset)[last()]").get()
    # the map image path is "/static/{longitude},{latitude},{zoom}/..."
    coordinates = gmap_source.split("/static/")[1].split("/")[0] if gmap_source else None
    agent_path = selector.xpath("//section[@aria-label='Contact agent']//a/@href").get()

    info = []
    for i in selector.xpath("//section[@aria-labelledby='key-info']//li"):
        title = i.xpath(".//p/text()").get()
        value = i.xpath(".//div/p/text()").get()

        if value is not None:
            info.append(
                {
                    "title": title,
                    "value": value
                }
            )

    nearby = []
    # the older markup had the stations and schools in the travel block (today it only matches an icon without text)
    points_of_interest = selector.xpath("//div[section[contains(@aria-label,'Travel')]]/section[3]//li/div[.//p]")
    if not points_of_interest:
        # the stations and schools lists under the map; a page without them gives an empty list
        points_of_interest = selector.xpath("//li[contains(@class, 'PointsOfInterest_pointsOfInterestListItem')]/div")
    for i in points_of_interest:
        distance = i.xpath(".//p[2]/text()").get()
        nearby.append(
            {
                "title": i.xpath(".//p[1]/text()").get(),
                "distance": float(distance.split(" ")[0]) if distance else None,
                "unit": distance.split(" ")[1] if distance else None,
            }
        )

    result = {
        "id": int(url.split("details/")[-1].split("/")[0]) if url else None,
        "url": url,
        "title": selector.xpath("//title/text()").get(),
        "address": selector.xpath("//address/text()").get(),
        "price": {
            # "£925,000" on sale pages, "£1,500 pcm" on rental pages
            "amount": int(price.split(" ")[0].replace("£", "").replace(",", "")) if price else None,
            "currency": "£",
        },
        # srcset values read "<image link>:p 480w" (a link that answers 404): keep the link, as the search does
        "gallery": [
            src.split(":p")[0]
            for src in selector.xpath("//li[contains(@data-key,'gallery')]/picture/source[last()]/@srcset").getall()
        ],
        "epcRating": selector.xpath("//p[contains(text(),'EPC')]/text()").get(),
        # "1,023 sq. ft" (any text containing "ft", such as "after", matched before)
        "floorArea": selector.xpath("//p[contains(text(),'sq. ft')]/text()").get(),
        "numOfReceptions": int(receptions.split(" ")[0]) if receptions else None,
        "numOfBathrooms": int(baths.split(" ")[0]) if baths else None,
        "numOfBedrooms": int(beds.split(" ")[0]) if beds else None,
        # the badges next to the price ("New home", "Leasehold", ...); the older markup had them as the first list
        "propertyTags": selector.xpath("//ul[contains(@class, 'Tags_tagsList')]/li//text()").getall()
        or selector.xpath("(//section/ul)[1]/li/p/text()").getall(),
        "propertyInfo": info,
        "propertyDescription": selector.xpath("//section[@aria-labelledby='about']/ul/li/p/span/text()").getall(),
        "coordinates": {
            "googleMapeSource": gmap_source,
            "latitude": float(coordinates.split(",")[1]) if coordinates else None,
            "longitude": float(coordinates.split(",")[0]) if coordinates else None,
        },
        "nearby": nearby,
        "agent": {
            "name": selector.xpath("//section[@aria-label='Contact agent']//p/text()").get(),
            "logo": selector.xpath("//section[@aria-label='Contact agent']//img/@src").get(),
            "url": "https://www.zoopla.co.uk" + agent_path if agent_path else None,
        }
    }

    return result


async def scrape_properties(urls: List[str]):
    """scrape zoopla property listings from property pages"""
    to_scrape = [
        ScrapeConfig(
            url,
            **BASE_CONFIG,
            render_js=True,
            auto_scroll=True,
            # Wait for property content or a search redirect, which the parser reports.
            wait_for_selector="//section[@aria-labelledby='about'] | //*[@data-testid='regular-listings']",
        )
        for url in urls
    ]
    properties = []
    # scrape all page URLs concurrently
    async for result in SCRAPFLY.concurrent_scrape(to_scrape):
        try:
            if isinstance(result, Exception):
                raise result
            log.info("scraping property page {}", result.context["url"])
            properties.append(parse_property(result))
        except Exception as e:
            log.error("An error occurred while scraping property pages: {}", e)
            continue
    return properties


def parse_search(response: ScrapeApiResponse):
    """parse property data from Zoopla search pages"""
    selector = response.selector
    data = []
    total_results = int(
        json.loads(selector.xpath("//script[@id='__ZAD_TARGETING__']/text()").get())["search_results_count"]
    )
    boxes = selector.xpath("//div[@data-testid='regular-listings']/div")
    _results_count = len(boxes)
    total_pages = total_results // _results_count

    for box in boxes:
        url = box.xpath(".//a/@href").get()
        # the results list also holds article cards (e.g. "/discover/buying/..."), not listings
        if not url or "/details/" not in url:
            continue
        price = box.xpath(".//p[contains(@class, 'priceText')]/text()").get()
        sq_ft = box.xpath(".//span[contains(text(),'sq ft')]/text()").get()
        sq_ft = int(sq_ft.split(" ")[0].strip("~,")) if sq_ft else None
        listed_on = box.xpath(".//li[contains(text(), 'Listed on')]/text()").get()
        listed_on = listed_on.split("on")[-1].strip() if listed_on else None
        bathrooms = box.xpath(".//span[(contains(text(), 'bath'))]/text()").get()
        bedrooms = box.xpath(".//span[(contains(text(), 'bed'))]/text()").get()
        livingrooms = box.xpath(".//span[(contains(text(), 'reception'))]/text()").get()
        image = box.xpath(".//picture/source/@srcset").get()
        # the agency logo of this card (a relative path, "//img" would give every card the page's first agency)
        agency = box.xpath(".//img[contains(@src,'agent')]/@alt").get()
        item = {
            "price": int(price.split(" ")[0].replace("£", "").replace(",", "")) if price else None,
            "priceCurrency": "Sterling pound £",
            "url": "https://www.zoopla.co.uk" + url.split("?")[0] if url else None,
            "image": image.split(":p")[0] if image else None,
            "address": box.xpath(".//address/text()").get(),
            "squareFt": sq_ft,
            "numBathrooms": int(bathrooms.split(" ")[0]) if bathrooms else None,
            "numBedrooms": int(bedrooms.split(" ")[0]) if bedrooms else None,
            "numLivingRoom": int(livingrooms.split(" ")[0]) if livingrooms else None,
            "description": box.xpath(".//a[address]/p/text()").get(),
            "justAdded": bool(box.xpath(".//div[text()='Just added']/text()").get()),
            "agency": agency
        }
        # a featured listing can be shown again further down the same page: keep it once
        if any(listed["url"] == item["url"] for listed in data):
            continue
        data.append(item)
    return {"search_data": data, "total_pages": total_pages}


async def scrape_search(
    scrape_all_pages: bool,
    location_slug: str,
    max_scrape_pages: int = 10,
    query_type: Literal["for-sale", "to-rent"] = "for-sale",
) -> List[Dict]:
    """scrape zoopla search pages for property listings"""
    # scrape the first search page first
    first_page = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url=f"https://www.zoopla.co.uk/{query_type}/property/{location_slug}",
            **BASE_CONFIG,
            render_js=True,
            auto_scroll=True,
            rendering_wait=5000,
            wait_for_selector="//p[@data-testid='total-results']",
        )
    )
    data = parse_search(first_page)
    # extract property listings
    search_data = data["search_data"]
    # get the number of the available search pages
    max_search_pages = data["total_pages"]
    # scrape all available pages in the search if scrape_all_pages = True or max_search_pages > max_scrape_pages
    if scrape_all_pages == False and max_scrape_pages < max_search_pages:
        total_pages_to_scrape = max_scrape_pages
    else:
        total_pages_to_scrape = max_search_pages
    log.info(
        "scraping search page {} remaining ({} more pages)",
        first_page.context["url"],
        total_pages_to_scrape - 1,
    )
    # add the remaining search pages to a scraping list
    _other_pages = [
        ScrapeConfig(f"{first_page.context['url']}?pn={page}", **BASE_CONFIG, render_js=True)
        for page in range(2, total_pages_to_scrape + 1)
    ]
    # scrape the remaining search page concurrently
    try:
        async for result in SCRAPFLY.concurrent_scrape(_other_pages):
            if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
                log.error(f"skipping a page that could not be scraped: {result}")
                continue
            page_data = parse_search(result)["search_data"]
            # a later page can list properties that an earlier page already had: keep each listing once
            seen = {item["url"] for item in search_data if item["url"]}
            search_data.extend(item for item in page_data if item["url"] not in seen)
    except Exception as e:
        log.error("An error occurred while scraping search pages: {}", e)
        pass

    log.info(
        "scraped {} search listings from {}",
        len(search_data),
        first_page.context["url"],
    )
    return search_data
