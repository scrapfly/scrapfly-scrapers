"""
This is an example web scraper for Apple App Store (apps.apple.com, itunes.apple.com).

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import asyncio
import json
import os
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    "unblocker": True,
    "country": "US",
}

# requests of page 1 of the iTunes reviews feed when it answers empty, and the base delay between them (seconds)
_REVIEW_FEED_ATTEMPTS = 3
_REVIEW_FEED_RETRY_DELAY = 5
# the iTunes reviews feed dates its reviews in Apple's (Cupertino) time; without a time zone database (Windows
# without the tzdata package) the fallback's dates stay in UTC, the same instants
try:
    _FEED_TIMEZONE = ZoneInfo("America/Los_Angeles")
except ZoneInfoNotFoundError:
    _FEED_TIMEZONE = timezone.utc


def _label(entry: Dict, key: str) -> Optional[str]:
    """RSS feed values are wrapped like {"label": "..."}"""
    return (entry.get(key) or {}).get("label")


def parse_app_metadata(response: ScrapeApiResponse, app_id: str, country: str) -> Dict:
    """parse app metadata from the iTunes lookup API"""
    data = json.loads(response.content)
    if not data.get("resultCount"):
        raise ValueError(f"App {app_id} not found in {country} storefront")

    app = data["results"][0]
    price = app.get("price") or 0

    return {
        "appId": str(app.get("trackId", app_id)),
        "bundleId": app.get("bundleId"),
        "title": app.get("trackName"),
        "description": app.get("description"),
        "summary": app.get("releaseNotes"),
        "developer": app.get("artistName"),
        "developerId": app.get("artistId"),
        "developerUrl": app.get("artistViewUrl"),
        "seller": app.get("sellerName"),
        "sellerUrl": app.get("sellerUrl"),
        "genre": app.get("primaryGenreName"),
        "genres": app.get("genres", []),
        "genreIds": app.get("genreIds", []),
        "price": price,
        "free": price == 0,
        "currency": app.get("currency"),
        "formattedPrice": app.get("formattedPrice"),
        "score": app.get("averageUserRating"),
        "scoreCurrentVersion": app.get("averageUserRatingForCurrentVersion"),
        "ratings": app.get("userRatingCount"),
        "ratingsCurrentVersion": app.get("userRatingCountForCurrentVersion"),
        "version": app.get("version"),
        "released": app.get("releaseDate"),
        "updated": app.get("currentVersionReleaseDate"),
        "contentRating": app.get("contentAdvisoryRating") or app.get("trackContentRating"),
        "minimumOsVersion": app.get("minimumOsVersion"),
        "fileSizeBytes": app.get("fileSizeBytes"),
        "languages": app.get("languageCodesISO2A", []),
        "icon": app.get("artworkUrl512") or app.get("artworkUrl100"),
        "screenshots": app.get("screenshotUrls", []),
        "ipadScreenshots": app.get("ipadScreenshotUrls", []),
        "appletvScreenshots": app.get("appletvScreenshotUrls", []),
        "supportedDevices": app.get("supportedDevices", []),
        "advisories": app.get("advisories", []),
        "features": app.get("features", []),
        "url": app.get("trackViewUrl"),
        "country": country.lower(),
    }


def _extract_ios_version(operating_system: Optional[str]) -> Optional[str]:
    """pull "17.0" out of a string like "Requires iOS 17.0 or later" """
    if not operating_system:
        return None
    match = re.search(r"iOS[\s\u00a0]*([\d.]+)", operating_system)
    return match.group(1) if match else operating_system


def parse_app_metadata_from_page(response: ScrapeApiResponse, app_id: str, country: str) -> Dict:
    """fallback parser: read the ld+json block embedded in the apps.apple.com page.

    Used when the iTunes lookup API has no data for the app/country combo.
    Only a subset of fields (compared to parse_app_metadata) is available here.
    """
    script = response.selector.css('script#software-application[type="application/ld+json"]::text').get()
    data = json.loads(script) if script else {}
    if data.get("@type") != "SoftwareApplication" or not data.get("name"):
        raise ValueError(f"No app metadata found on apps.apple.com page for {app_id}")

    offers = data.get("offers") or {}
    rating = data.get("aggregateRating") or {}
    author = data.get("author") or {}
    price = offers.get("price") or 0
    genres = [genre for genre in (data.get("applicationCategory"), data.get("applicationSubCategory")) if genre]
    devices = [device.strip() for device in (data.get("availableOnDevice") or "").split(",") if device.strip()]

    return {
        "appId": str(app_id),
        "bundleId": None,
        "title": data.get("name"),
        "description": data.get("description"),
        "summary": None,
        "developer": author.get("name"),
        "developerId": None,
        "developerUrl": author.get("url"),
        "seller": author.get("name"),
        "sellerUrl": None,
        "genre": genres[0] if genres else None,
        "genres": genres,
        "genreIds": [],
        "price": price,
        "free": price == 0,
        "currency": offers.get("priceCurrency"),
        "formattedPrice": "Free" if price == 0 else None,
        "score": rating.get("ratingValue"),
        "scoreCurrentVersion": rating.get("ratingValue"),
        "ratings": rating.get("reviewCount"),
        "ratingsCurrentVersion": rating.get("reviewCount"),
        "version": None,
        "released": None,
        "updated": None,
        "contentRating": None,
        "minimumOsVersion": _extract_ios_version(data.get("operatingSystem")),
        "fileSizeBytes": None,
        "languages": [],
        "icon": data.get("image"),
        "screenshots": [],
        "ipadScreenshots": [],
        "appletvScreenshots": [],
        "supportedDevices": devices,
        "advisories": [],
        "features": [],
        "url": response.scrape_result.get("url") or response.config["url"],
        "country": country.lower(),
    }


def parse_reviews(response: ScrapeApiResponse) -> List[Dict]:
    """parse customer reviews from the iTunes RSS JSON feed"""
    data = json.loads(response.content)
    entries = data.get("feed", {}).get("entry") or []
    if isinstance(entries, dict):
        entries = [entries]

    reviews = []
    for entry in entries:
        if not entry.get("im:rating"):
            continue
        author = entry.get("author", {})
        link = entry.get("link", {}).get("attributes", {})
        reviews.append({
            "reviewId": _label(entry, "id"),
            "userName": author.get("name", {}).get("label"),
            "userUrl": author.get("uri", {}).get("label"),
            "title": _label(entry, "title"),
            "content": _label(entry, "content"),
            "score": int(_label(entry, "im:rating") or 0),
            "version": _label(entry, "im:version"),
            "voteSum": int(_label(entry, "im:voteSum") or 0),
            "voteCount": int(_label(entry, "im:voteCount") or 0),
            "updated": _label(entry, "updated"),
            "url": link.get("href"),
        })
    return reviews


async def scrape_app_metadata(app_id: str, country: str = "us") -> Dict:
    """scrape app metadata via the iTunes lookup API, falling back to the apps.apple.com page"""
    lookup_url = f"https://itunes.apple.com/lookup?id={app_id}&country={country}"
    response = await SCRAPFLY.async_scrape(ScrapeConfig(lookup_url, **BASE_CONFIG))

    try:
        metadata = parse_app_metadata(response, app_id, country)
    except:
        log.info("no iTunes data for {}, falling back to apps.apple.com", app_id)
        page_url = f"https://apps.apple.com/{country}/app/id{app_id}"
        response = await SCRAPFLY.async_scrape(ScrapeConfig(page_url, **BASE_CONFIG))
        metadata = parse_app_metadata_from_page(response, app_id, country)

    log.success("scraped metadata for {} ({})", metadata["title"], app_id)
    return metadata


def _feed_date(value: Optional[str]) -> Optional[str]:
    """turn the page's UTC date ("2025-03-28T21:44:08.000Z") into the feed's form ("2025-03-28T14:44:08-07:00")"""
    if not value:
        return value
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        log.warning("unexpected review date format on apps.apple.com: {}", value)
        return value
    return moment.astimezone(_FEED_TIMEZONE).isoformat(timespec="seconds")


def parse_reviews_from_page(response: ScrapeApiResponse) -> List[Dict]:
    """fallback parser: read the reviews the apps.apple.com reviews page shows, from its serialized-server-data JSON
    (data[].data.shelfMapping.allProductReviews.items[].review).

    Used when the iTunes reviews feed answers empty. The page shows fewer reviews than the feed, and does not publish
    the app version, the votes or the reviewer's link: those fields (version, voteSum, voteCount, userUrl, url) are
    None in the records it returns.
    """
    script = response.selector.css("script#serialized-server-data::text").get()
    if not script:
        raise ValueError("No serialized-server-data script on the apps.apple.com reviews page")
    data = json.loads(script)
    pages = data.get("data") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        raise ValueError("Unexpected serialized-server-data shape on the apps.apple.com reviews page")

    reviews = []
    shelf_found = False
    for page in pages:
        page_data = page.get("data") if isinstance(page, dict) else None
        shelves = page_data.get("shelfMapping") if isinstance(page_data, dict) else None
        shelf = shelves.get("allProductReviews") if isinstance(shelves, dict) else None
        if not isinstance(shelf, dict):
            continue
        shelf_found = True
        for item in shelf.get("items") or []:
            review = item.get("review") if isinstance(item, dict) else None
            if not isinstance(review, dict) or review.get("$kind") != "Review" or not review.get("id"):
                continue
            rating = review.get("rating")
            reviews.append({
                "reviewId": str(review["id"]),
                "userName": review.get("reviewerName"),
                "userUrl": None,
                "title": review.get("title"),
                "content": review.get("contents"),
                "score": int(rating) if rating is not None else None,
                "version": None,
                "voteSum": None,
                "voteCount": None,
                "updated": _feed_date(review.get("date")),
                "url": None,
            })
    if not shelf_found:
        log.warning("no allProductReviews shelf on the apps.apple.com reviews page")
    return reviews


def _review_feed_config(app_id: str, country: str, page: int, use_cache: bool = True) -> ScrapeConfig:
    config = BASE_CONFIG if use_cache else {**BASE_CONFIG, "cache": False}
    return ScrapeConfig(
        url=f"https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json",
        **config,
    )


async def _scrape_first_feed_page(app_id: str, country: str) -> List[Dict]:
    """scrape page 1 of the iTunes reviews feed, retrying it alone when it answers empty or fails in a retryable way.
    Apple answers the feed empty to some of the requests, at times to every one of them for hours."""
    for attempt in range(_REVIEW_FEED_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_REVIEW_FEED_RETRY_DELAY * attempt)
        try:
            # retries skip the cache: a cached empty answer would come back every time
            response = await SCRAPFLY.async_scrape(_review_feed_config(app_id, country, 1, use_cache=attempt == 0))
        except ScrapflyError as error:
            log.warning("the iTunes reviews feed failed for {} (attempt {}): {}", app_id, attempt + 1, error)
            if not error.is_retryable:
                break  # asking again would fail the same way: the apps.apple.com reviews page may still show them
            continue
        reviews = parse_reviews(response)
        if reviews:
            return reviews
        log.info("the iTunes reviews feed answered empty for {} (attempt {})", app_id, attempt + 1)
    return []


async def scrape_reviews(app_id: str, country: str = "us", max_pages: int = None) -> List[Dict]:
    """scrape app reviews via the iTunes customer reviews RSS feed"""
    pages = min(max_pages or 10, 10)

    reviews = await _scrape_first_feed_page(app_id, country)
    if reviews and pages > 1:
        to_scrape = [_review_feed_config(app_id, country, page) for page in range(2, pages + 1)]
        async for response in SCRAPFLY.concurrent_scrape(to_scrape):
            if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
                log.error(f"skipping a page that could not be scraped: {response}")
                continue
            reviews.extend(parse_reviews(response))

    if not reviews:
        # the app's reviews page shows some of them, without version, votes and links (those fields are None)
        log.warning("the iTunes reviews feed has no reviews for {}, falling back to apps.apple.com (partial records)", app_id)
        page_url = f"https://apps.apple.com/{country}/app/id{app_id}?see-all=reviews"
        try:
            response = await SCRAPFLY.async_scrape(ScrapeConfig(page_url, **BASE_CONFIG))
            reviews = parse_reviews_from_page(response)
        except (ScrapflyError, ValueError) as error:
            # as before this fallback existed: no reviews, and the log says why
            log.error("the apps.apple.com reviews page of {} could not be read: {}", app_id, error)
            reviews = []

    log.success("scraped {} reviews for {}", len(reviews), app_id)
    return reviews