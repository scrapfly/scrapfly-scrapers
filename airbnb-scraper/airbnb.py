"""
This is an example web scraper for airbnb.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import re
import json
import base64
from urllib.parse import urlencode, quote
from typing import Dict, List, Optional, TypedDict
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyScrapeError, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    "unblocker": True,
    "country": "US",
    "proxy_pool": "public_residential_pool",
    "render_js": True,
}


class AirbnbSearchResult(TypedDict):
    id: str
    url: str
    title: Optional[str]
    room_type: Optional[str]
    rating: Optional[float]
    review_count: Optional[int]
    price_total: Optional[str]


class AirbnbProperty(TypedDict):
    url: str
    id: str
    title: Optional[str]
    description: Optional[str]
    room_type: Optional[str]
    overview: Optional[List[str]]
    amenities: Optional[List[str]]
    images: Optional[List[str]]
    host: Optional[Dict]
    coordinates: Optional[Dict]
    location: Optional[str]
    person_capacity: Optional[int]
    rating: Optional[float]
    review_count: Optional[int]
    price_per_night: Optional[str]
    price_total: Optional[str]
    reviews: Optional[List[Dict]]


class AirbnbReview(TypedDict):
    id: str
    reviewer: Optional[str]
    rating: Optional[int]
    date: Optional[str]
    text: Optional[str]
    response: Optional[str]


def _build_search_url(
    query: str,
    check_in: Optional[str] = None,
    check_out: Optional[str] = None,
    adults: int = 1,
    cursor: Optional[str] = None,
) -> str:
    params = {"query": query, "adults": str(adults)}
    if check_in:
        params["checkin"] = check_in
    if check_out:
        params["checkout"] = check_out
    if cursor:
        params["cursor"] = cursor
    slug = quote(query.replace(", ", "-").replace(" ", "-"))
    return f"https://www.airbnb.com/s/{slug}/homes?{urlencode(params)}"


def _parse_search_payloads(response: ScrapeApiResponse) -> List[Dict]:
    """extract the staysSearch result payloads embedded in a search page"""
    match = re.search(r'id="data-deferred-state-0"[^>]*>(.*?)</script>', response.content, re.DOTALL)
    if not match:
        return []

    niobe = json.loads(match.group(1).strip()).get("niobeClientData", [])
    payloads = []
    for entry in niobe:
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        if not entry[0].startswith("StaysSearch:"):
            continue
        payloads.append(entry[1]["data"]["presentation"]["staysSearch"]["results"])
    return payloads


def parse_page_cursors(response: ScrapeApiResponse) -> List[str]:
    """parse the pagination cursor of every available search page

    search pagination is cursor based - the ?page= parameter is ignored by
    Airbnb and returns the first page again, so the cursors have to be taken
    from the embedded JSON of the first page
    """
    for payload in _parse_search_payloads(response):
        cursors = (payload.get("paginationInfo") or {}).get("pageCursors") or []
        if cursors:
            return cursors
    return []


def parse_search(response: ScrapeApiResponse) -> List[AirbnbSearchResult]:
    """parse search results from an Airbnb search page"""
    results = []

    for payload in _parse_search_payloads(response):
        for item in payload["searchResults"]:
            raw_id = item.get("demandStayListing", {}).get("id", "")
            try:
                listing_id = base64.b64decode(raw_id + "==").decode().split(":")[-1]
            except Exception:
                listing_id = raw_id

            rating = None
            review_count = None
            rating_str = item.get("avgRatingLocalized") or ""
            m = re.match(r"([\d.]+)\s*\((\d+)\)", rating_str)
            if m:
                rating = float(m.group(1))
                review_count = int(m.group(2))

            price = item.get("structuredDisplayPrice", {}).get("primaryLine", {}).get("accessibilityLabel")
            # the listing name moved to nameLocalized, subtitle is now a highlight line
            name = (item.get("nameLocalized") or {}).get("localizedStringWithTranslationPreference")
            results.append(
                {
                    "id": listing_id,
                    "url": f"https://www.airbnb.com/rooms/{listing_id}",
                    "title": item.get("title"),
                    "room_type": name or item.get("subtitle"),
                    "rating": rating,
                    "review_count": review_count,
                    "price_total": price,
                }
            )

    return results


def parse_property(response: ScrapeApiResponse) -> AirbnbProperty:
    """parse property data from an Airbnb listing page"""
    match = re.search(r'id="data-deferred-state-0"[^>]*>(.*?)</script>', response.content, re.DOTALL)
    if not match:
        raise ValueError("data-deferred-state-0 script tag not found")

    niobe = json.loads(match.group(1).strip()).get("niobeClientData", [])
    pdp_data = None
    listing_id = ""

    for entry in niobe:
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        key, val = entry[0], entry[1]
        if not key.startswith("StaysPdpSections"):
            continue
        pdp_data = val
        raw_id = re.search(r'demandStayListingId":"([^"]+)"', key).group(1)
        listing_id = base64.b64decode(raw_id + "==").decode().split(":")[-1]
        break

    if not pdp_data:
        raise ValueError("StaysPdpSections data not found")

    node = pdp_data["data"]["node"]
    pdp = node["pdpPresentation"]
    sections = pdp_data["data"]["presentation"]["stayProductDetailPage"]["sections"]
    # some pages leave the sharing data out of the page metadata; the listing's own copy has the same property type
    sharing = sections["metadata"].get("sharingConfig") or pdp["sharingConfig"]

    # homes carry {"content": {"localizedString": ...}}, hotel listings a plain {"text": ...}
    title = pdp["title"]["content"]["localizedString"] if "content" in pdp["title"] else pdp["title"]["text"]
    descriptions = pdp["descriptions"]
    if descriptions.get("longDescriptionHtml"):
        description = descriptions["longDescriptionHtml"]["localizedString"]
    else:
        # hotel listings have no long description, only a short one
        description = descriptions["shortDescriptionHtml"]["content"]["localizedString"]
    overview = pdp["overview"]["items"]
    room_type = sharing["propertyType"]
    person_capacity = pdp["personCapacity"]

    amenities = []
    for group in pdp["amenities"]["seeAllAmenitiesGroups"]:
        for amenity in group["amenities"]:
            if amenity.get("available") is False:  # the "Not included" group lists what the place does not have
                continue
            amenities.append(amenity["title"])

    images = []
    for edge in pdp["heroMedia"]["edges"]:
        images.append(edge["node"]["image"]["uri"])

    host = None
    coordinates = None
    location = None
    price_per_night = None
    price_total = None
    rating = None
    review_count = None

    xhr_calls = response.scrape_result.get("browser_data", {}).get("xhr_call", [])
    section_list = list(sections["sections"])
    for call in xhr_calls:
        if "StaysPdpSections" not in call.get("url", ""):
            continue
        try:
            body = json.loads(call["response"]["body"])
        except (KeyError, TypeError, ValueError):
            continue
        hydrated = (((body.get("data") or {}).get("presentation") or {}).get("stayProductDetailPage") or {}).get("sections") or {}
        section_list.extend(hydrated.get("sections") or [])
    for call in xhr_calls:
        if "StaysPdpBookItQuery" not in call.get("url", ""):
            continue
        # some pages send the price only in the booking box's own request
        try:
            book_it = json.loads(call["response"]["body"])["data"]["node"]["pdpPresentation"]["bookIt"]
        except (KeyError, TypeError, ValueError):
            continue
        section_list.append({"sectionComponentType": "BOOK_IT_SIDEBAR", "section": book_it})

    for section in section_list:
        kind = section["sectionComponentType"]
        data = section.get("section") or {}

        if kind == "MEET_YOUR_HOST":
            card = data.get("cardData")  # older payloads; newer ones ship an empty stub here
            if card:
                host = {"name": card["name"], "is_superhost": card["isSuperhost"]}
        elif kind == "LOCATION_PDP":
            # older payloads inline the location here; newer ones ship an empty stub
            if data.get("lat") is not None:
                coordinates = {"lat": data["lat"], "lng": data["lng"]}
            location = location or data.get("subtitle")
        elif kind == "BOOK_IT_SIDEBAR":
            display_price = data.get("structuredDisplayPrice") or {}
            line = display_price.get("primaryLine") or {}
            # hotel listings split the line into parts, e.g. "From", "$771", "for 3 nights"
            for part in line.get("orderedComponents") or []:
                line = {**line, **part}
            # per-night lines carry "price"; discounted total lines carry "discountedPrice"
            price = line.get("price") or line.get("discountedPrice")
            qualifier = line.get("qualifier") or ""
            if price:
                price_total = f"{price} {qualifier}".strip()
                if re.fullmatch(r"(per\s+)?night", qualifier.strip(), re.IGNORECASE):
                    price_per_night = price
            if not price_per_night:
                # nightly rate only appears in the breakdown, e.g. "7 nights x $203.44"
                for group in (display_price.get("explanationData") or {}).get("priceDetails") or []:
                    for item in group.get("items") or []:
                        m = re.search(r"nights?\s*x\s*([$£€][\d,.]+)", item.get("description") or "")
                        if m:
                            price_per_night = m.group(1)
                            break
        elif kind == "REVIEWS_DEFAULT":
            rating = data.get("overallRating")
            review_count = data.get("overallCount")

    pdp_location = pdp.get("location") or {}
    if coordinates is None and pdp_location.get("latitude") is not None:
        coordinates = {"lat": pdp_location["latitude"], "lng": pdp_location["longitude"]}
    # hotel listings have no subtitle, they show their street address instead
    location = location or pdp_location.get("subtitle") or (pdp_location.get("exactAddress") or {}).get("address")

    if host is None:
        passport = (pdp.get("hostInfo") or {}).get("passportData") or {}
        if passport:
            host = {"name": passport.get("name"), "is_superhost": passport.get("isSuperhost")}

    rating_stats = pdp.get("quality", {}).get("listingRatingStats", {}).get("overallRatingStats", {})
    rating = rating or rating_stats.get("ratingAverage")
    review_count = review_count or (int(rating_stats.get("ratingCount") or 0) or None)

    reviews = []
    xhr_calls = response.scrape_result.get("browser_data", {}).get("xhr_call", [])
    for call in xhr_calls:
        if "StaysPdpReviewsQuery" not in call.get("url", ""):
            continue
        review_data = json.loads(call["response"]["body"])
        for review in review_data["data"]["presentation"]["stayProductDetailPage"]["reviews"]["reviews"]:
            reviews.append(
                {
                    "id": review["id"],
                    "reviewer": review["reviewer"]["firstName"],
                    "rating": review["rating"],
                    "date": review["localizedDate"],
                    "text": review["comments"],
                    "response": review.get("response"),
                }
            )

    url = response.context.get("url", f"https://www.airbnb.com/rooms/{listing_id}")

    return {
        "url": url,
        "id": listing_id,
        "title": title,
        "description": description,
        "room_type": room_type,
        "overview": overview,
        "amenities": amenities,
        "images": images,
        "host": host,
        "coordinates": coordinates,
        "location": location,
        "person_capacity": person_capacity,
        "rating": rating,
        "review_count": review_count,
        "price_per_night": price_per_night,
        "price_total": price_total,
        "reviews": reviews or None,
    }


async def scrape_listings(
    query: str,
    check_in: Optional[str] = None,
    check_out: Optional[str] = None,
    adults: int = 1,
    max_pages: int = 3,
) -> List[AirbnbSearchResult]:
    """scrape Airbnb search results for a location"""
    # scrape the first page, which also carries the cursors of all other pages
    first_url = _build_search_url(query, check_in, check_out, adults)
    log.info(f"scraping first search page: {first_url}")
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(first_url, **BASE_CONFIG, rendering_wait=5000))

    results = parse_search(first_page)
    if not results:
        log.error(f"query {query} found no results")
        return []
    seen = {item["id"] for item in results}
    log.success(f"scraped {len(results)} listings from the first page")

    # the first cursor points back at the page we already have
    all_cursors = parse_page_cursors(first_page)
    cursors = all_cursors[1:max_pages]
    if not cursors:
        return results

    log.info(f"scraping {len(cursors)} more pages of {len(all_cursors)} total")
    to_scrape = [
        ScrapeConfig(
            _build_search_url(query, check_in, check_out, adults, cursor), **BASE_CONFIG, rendering_wait=5000
        )
        for cursor in cursors
    ]
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        # Airbnb reshuffles results between requests so pages can overlap
        page_results = [item for item in parse_search(response) if item["id"] not in seen]
        seen.update(item["id"] for item in page_results)
        results.extend(page_results)
        log.success(f"scraped {len(page_results)} listings (total: {len(results)})")

    return results


async def _scrape_property_page(url: str, full_url: str) -> ScrapeApiResponse:
    """scrape a property page and wait for its reviews request; a page without one is scraped again without the wait"""
    try:
        return await SCRAPFLY.async_scrape(
            ScrapeConfig(
                full_url,
                **BASE_CONFIG,
                rendering_wait=15000,
                wait_for_selector="xhr:StaysPdpReviewsQuery",
            )
        )
    except ScrapflyScrapeError as e:
        if e.code != "ERR::SCRAPE::DOM_SELECTOR_NOT_FOUND":
            raise
        log.warning(f"no reviews XHR on {url}, scraping without reviews")
        return await SCRAPFLY.async_scrape(ScrapeConfig(full_url, **BASE_CONFIG, rendering_wait=15000))


async def scrape_properties(
    urls: List[str],
    check_in: Optional[str] = None,
    check_out: Optional[str] = None,
    adults: int = 1,
) -> List[AirbnbProperty]:
    """scrape Airbnb property pages

    check_in/check_out (YYYY-MM-DD) are required for price fields
    without stay dates Airbnb returns no pricing data
    """
    results = []
    for url in urls:
        params = {"adults": str(adults)}
        if check_in:
            params["check_in"] = check_in
        if check_out:
            params["check_out"] = check_out
        full_url = url + ("&" if "?" in url else "?") + urlencode(params)
        log.info(f"scraping property page: {full_url}")
        try:
            response = await _scrape_property_page(url, full_url)
        except ScrapflyError as e:
            # a page that could not be scraped (e.g. a room id the site answers with 404) is skipped
            # instead of losing the properties already scraped
            log.error(f"skipping {url}: {e}")
            continue

        results.append(parse_property(response))
    return results
