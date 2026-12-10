"""
This is an example web scraper for yelp.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
import math
import re
import base64
import jmespath
from html import unescape
from typing import Dict, List, TypedDict
from urllib.parse import parse_qs, urlencode, urlparse
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass yelp.com web scraping blocking
    "unblocker": True,
    # set the proxy country to US
    "country": "US",
    # set the proxy pool to residential
    "proxy_pool": "public_residential_pool",
}


class Review(TypedDict):
    id: str
    userId: str
    business: dict
    user: dict
    comment: dict
    rating: int
    # and more


def parse_page(response: ScrapeApiResponse):
    """parse business data from yelp business pages"""
    sel = response.selector
    xpath = lambda xp: sel.xpath(xp).get(default="").strip()
    open_hours = {}
    for day in sel.xpath('//th/p[contains(@class,"day-of-the-week")]'):
        name = day.xpath("text()").get().strip()
        # a day can have several opening ranges ("10:00 AM - 3:00 PM", "3:30 PM - 11:00 PM"): keep them all
        value = ", ".join(t.strip() for t in day.xpath("../following-sibling::td//p/text()").getall() if t.strip())
        open_hours[name.lower()] = value

    address = xpath('//a[contains(text(),"Get Directions")]/../following-sibling::p/text()')
    if not address:
        # the "Get Directions" block is gone from the page (2026-11); the page's schema.org data has the address
        for script in sel.xpath("//script[@type='application/ld+json']/text()").getall():
            if match := re.search(r'\{"@type":"PostalAddress"[^{}]*\}', script):
                postal = json.loads(match.group())
                street, city = postal.get("streetAddress", ""), postal.get("addressLocality", "")
                address = f'{street} {city}, {postal.get("addressRegion", "")} {postal.get("postalCode", "")}'.strip()
                break

    return dict(
        name=xpath("//h1/text()"),
        website=xpath('//p[contains(text(),"Business website")]/following-sibling::p/a/text()'),
        phone=xpath('//p[contains(text(),"Phone number")]/following-sibling::p/text()'),
        address=address,
        logo=xpath('//img[contains(@class,"businessLogo")]/@src'),
        claim_status="".join(sel.xpath('//span[span[contains(@class,"claim")]]/text()').getall()).strip().lower(),
        open_hours=open_hours,
    )


def parse_business_id(response: ScrapeApiResponse):
    """parse the business id from yelp business pages"""
    selector = response.selector
    business_id = selector.css('meta[name="yelp-biz-id"]::attr(content)').get()
    return business_id


def parse_review_data(response: ScrapeApiResponse):
    """parse review data from the JSON response"""
    data = json.loads(response.scrape_result["content"])
    business = (data[0].get("data") or {}).get("business")
    if not business:
        # the API can answer 200 with only an error, e.g. {"errors": [{"message": "503: Service Unavailable"}], "data": null}
        errors = "; ".join(error.get("message", "") for error in data[0].get("errors") or [])
        raise ValueError(f"yelp.com's review API answered without review data: {errors or data[0]}")
    reviews = business["reviews"]["edges"]
    parsed_reviews = []
    for review in reviews:
        result = jmespath.search(
            """{
            encid: encid,
            text: text.{full: full, language: language},
            rating: rating,
            feedback: feedback.{coolCount: coolCount, funnyCount: funnyCount, usefulCount: usefulCount},
            author: author.{encid: encid, displayName: displayName, displayLocation: displayLocation, reviewCount: reviewCount, friendCount: friendCount, businessPhotoCount: businessPhotoCount},
            business: business.{encid: encid, alias: alias, name: name},
            createdAt: createdAt.utcDateTime,
            businessPhotos: businessPhotos[].{encid: encid, photoUrl: photoUrl.url, caption: caption, helpfulCount: helpfulCount},
            businessVideos: businessVideos,
            availableReactions: availableReactionsContainer.availableReactions[].{displayText: displayText, reactionType: reactionType, count: count}
            }""",
            review["node"],
        )
        parsed_reviews.append(result)
    total_reviews = business["reviewCount"]
    return {"reviews": parsed_reviews, "total_reviews": total_reviews}


def parse_apollo_businesses(response: ScrapeApiResponse) -> Dict[str, Dict]:
    """parse the businesses of a search page from its apollo cache (<script data-apollo-state>), by business id"""
    script = response.selector.xpath("//script[@data-apollo-state]/text()").get() or ""
    # the cache is HTML-escaped JSON inside an HTML comment
    script = unescape(script).strip().removeprefix("<!--").removesuffix("-->")
    cache = json.loads(script) if script else {}

    def resolve(value):
        """apollo stores nested objects as {"__ref": "Type:id"} references to other cache entries"""
        if isinstance(value, dict):
            if "__ref" in value:
                return resolve(cache.get(value["__ref"], {}))
            return {key: resolve(val) for key, val in value.items()}
        if isinstance(value, list):
            return [resolve(val) for val in value]
        return value

    return {key.split(":", 1)[1]: resolve(value) for key, value in cache.items() if key.startswith("Business:")}


def business_summary(business: Dict, result: Dict, location: str) -> Dict:
    """the searchResultBusiness fields of a search result, from its apollo cache business entry"""
    address = (business.get("location") or {}).get("address") or {}
    service_area = (business.get("serviceArea") or {}).get("primaryLocation") or {}
    return {
        "alias": business.get("alias"),
        "alternateNames": business.get("alternateNames") or [],
        "businessUrl": result.get("businessUrl"),
        "categories": [
            {
                "title": category["title"],
                "url": "/search?" + urlencode({"find_desc": category["title"], "find_loc": location}),
            }
            for category in business.get("categories") or []
        ],
        "formattedAddress": address.get("addressLine1") or "",
        "isAd": result.get("isAd", False),
        "name": business.get("name"),
        "neighborhoods": (business.get("location") or {}).get("neighborhoods") or [],
        "parentBusiness": business.get("containerBusiness"),
        "phone": "",  # not in the cache
        "priceRange": business.get("priceRange") or "",
        "ranking": result.get("ranking"),
        "rating": business.get("rating"),
        "renderAdInfo": result.get("renderAdInfo", False),
        "reviewCount": business.get("reviewCount"),
        "serviceArea": service_area.get("formatted"),
        "serviceOfferingsCount": None,
    }


def parse_search(response: ScrapeApiResponse):
    """parse listing data from the search page's hidden JSON data"""
    search_data = []
    selector = response.selector
    script = selector.xpath("//script[@data-id='react-root-props']/text()").get()
    data = json.loads(script.split("react_root_props = ")[-1].rsplit(";", 1)[0])
    search_page_props = data.get("legacyProps", {}).get("searchAppProps", {}).get("searchPageProps", {})
    total_results = (
        search_page_props.get("paginationInfo", {}).get("totalResults")
        or search_page_props.get("searchContext", {}).get("totalResults")
        or 0
    )
    # organic results come without their business data (searchResultBusiness is null):
    # it is in the page's apollo cache, keyed by business id
    businesses = parse_apollo_businesses(response)
    location = parse_qs(urlparse(response.context["url"]).query).get("find_loc", [""])[0]
    for component in search_page_props.get("mainContentComponentsListProps", []):
        if component.get("type") == "themedAds":  # ad carousels repeating the ads listed above them
            continue
        # the result cards are in the sections' props.searchResults (or were the components themselves)
        results = (component.get("props") or {}).get("searchResults") or ([component] if component.get("bizId") else [])
        for result in results:
            if not result.get("bizId"):
                continue
            if result.get("searchResultBusiness") is None and result["bizId"] in businesses:
                result["searchResultBusiness"] = business_summary(businesses[result["bizId"]], result, location)
            if result.get("searchResultBusiness") is None:
                log.warning(f"search result {result['bizId']} has no business data, skipping it")
                continue
            search_data.append(result)
    return {"search_data": search_data, "total_results": total_results}


async def scrape_pages(urls: List[str]) -> List[Dict]:
    """scrape yelp business pages"""
    # add the business pages to a scraping list
    result = []
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        result.append(parse_page(response))
    log.success(f"scraped {len(result)} business pages")
    return result


async def request_reviews_api(url: str, start_index: int, business_id):
    """request the graphql API for review data"""
    pagionation_data = {"version": 1, "type": "offset", "offset": start_index}
    pagionation_data = json.dumps(pagionation_data)
    after = base64.b64encode(pagionation_data.encode("utf-8")).decode(
        "utf-8"
    )  # decode the pagination values for the payload

    payload = json.dumps(
        [
            {
                "operationName": "GetBusinessReviewFeed",
                "variables": {
                    "encBizId": f"{business_id}",
                    "reviewsPerPage": 10,
                    "selectedReviewEncId": "",
                    "hasSelectedReview": False,
                    "sortBy": "DATE_DESC",
                    "languageCode": "en",
                    "ratings": [5, 4, 3, 2, 1],
                    "isSearching": False,
                    "after": after,  # pagination parameter
                    "isTranslating": False,
                    "translateLanguageCode": "en",
                    "reactionsSourceFlow": "businessPageReviewSection",
                    "minConfidenceLevel": "HIGH_CONFIDENCE",
                    "highlightType": "",
                    "highlightIdentifier": "",
                    "isHighlighting": False,
                },
                "extensions": {
                    "operationType": "query",
                    # static value
                    "documentId": "ef51f33d1b0eccc958dddbf6cde15739c48b34637a00ebe316441031d4bf7681",
                },
            }
        ]
    )

    headers = {
        "authority": "www.yelp.com",
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "cache-control": "no-cache",
        "content-type": "application/json",
        "origin": "https://www.yelp.com",
        "referer": url,  # main business page URL
        "x-apollo-operation-name": "GetBusinessReviewFeed",
    }
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url="https://www.yelp.com/gql/batch",
            headers=headers,
            body=payload,
            method="POST",
            unblocker=True,
            country="US",
        )
    )
    return response


async def scrape_reviews(url: str, max_reviews: int = None) -> List[Review]:
    # first find business ID from business URL
    log.info("scraping the business id from the business page")
    response_business = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG, render_js=True))
    business_id = parse_business_id(response_business)

    log.info("scraping the first review page")
    # the review offsets count from 0 (offset 1 skips the newest review)
    first_page = await request_reviews_api(url=url, business_id=business_id, start_index=0)
    review_data = parse_review_data(first_page)
    reviews = review_data["reviews"]
    total_reviews = review_data["total_reviews"]

    # find total page count to scrape
    if max_reviews and max_reviews < total_reviews:
        total_reviews = max_reviews

    # next, scrape the remaining review pages
    log.info(f"scraping review pagination, remaining ({total_reviews // 10}) more pages")
    for offset in range(10, total_reviews, 10):
        try:
            response = await request_reviews_api(url=url, business_id=business_id, start_index=offset)
            new_review_data = parse_review_data(response)["reviews"]
            reviews.extend(new_review_data)
        except Exception as e:
            log.error("An error occurred while scraping search pages: {}", e)
            pass
    log.success(f"scraped {len(reviews)} reviews from review pages")
    return reviews


async def scrape_search(keyword: str, location: str, max_pages: int = None):
    """scrape single page of yelp search"""

    def make_search_url(offset):
        base_url = "https://www.yelp.com/search?"
        params = {"find_desc": keyword, "find_loc": location, "start": offset}
        return base_url + urlencode(params)
        # final url example:
        # https://www.yelp.com/search?find_desc=plumbers&find_loc=Seattle%2C+WA&start=10
        # "start" counts results from 0, like the site's own page links (start=1 skips the first result)

    log.info("scraping the first search page")
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(make_search_url(0), **BASE_CONFIG, render_js=True))
    data = parse_search(first_page)
    search_data = data["search_data"]
    total_results = data["total_results"]

    # find total page count to scrape
    total_pages = math.ceil(total_results / 10)  # each page contains 10 results
    if max_pages and max_pages < total_pages:
        total_pages = max_pages

    # add the remaining pages to a scraping list and scrape them concurrently
    log.info(f"scraping search pagination, remaining ({total_pages - 1}) more pages")
    other_pages = [
        ScrapeConfig(make_search_url(offset), **BASE_CONFIG, render_js=True)
        for offset in range(10, total_pages * 10, 10)
    ]
    async for response in SCRAPFLY.concurrent_scrape(other_pages):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a search page that could not be scraped: {response}")
            continue
        try:
            search_data.extend(parse_search(response)["search_data"])
        except Exception as e:
            log.error("An error occurred while scraping search pages: {}", e)
            pass
    log.success(f"scraped {len(search_data)} listings from search pages")
    return search_data
