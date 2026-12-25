"""
This is an example web scraper for capterra.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import os
import re
from typing import Dict, List, Optional, TypedDict
from urllib.parse import parse_qs, urljoin, urlparse

from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    "unblocker": True,
    "render_js": True,
    "country": "US",
    "proxy_pool": "public_residential_pool",
}


class CategoryProduct(TypedDict):
    product_id: str
    name: str
    url: str
    reviews_url: str
    logo: Optional[str]
    rating: Optional[float]
    review_count: Optional[int]
    rating_breakdown: Dict[str, Optional[float]]
    description: Optional[str]
    features: List[str]


class CategoryResult(TypedDict):
    total_pages: int
    products: List[CategoryProduct]


class ReviewRatings(TypedDict):
    overall: Optional[float]
    ease_of_use: Optional[float]
    features: Optional[float]
    value_for_money: Optional[float]
    customer_service: Optional[float]
    likelihood_to_recommend: Optional[int]


class Review(TypedDict):
    title: str
    date: Optional[str]
    reviewer_name: str
    reviewer_role: Optional[str]
    reviewer_industry: Optional[str]
    reviewer_usage_duration: Optional[str]
    reviewer_avatar: Optional[str]
    ratings: ReviewRatings
    review_body: Optional[str]
    pros: Optional[str]
    cons: Optional[str]


class ReviewResult(TypedDict):
    total_pages: int
    reviews: List[Review]


def parse_category_page(response: ScrapeApiResponse) -> List[CategoryProduct]:
    """Parse product listings from a Capterra category page."""
    sel = response.selector
    base_url = "https://www.capterra.com"
    products = []

    for card in sel.css('[data-testid^="product-card-container-"]'):
        product_id_match = re.search(
            r"product-card-container-(\d+)",
            card.css("::attr(data-testid)").get(""),
        )
        if not product_id_match:
            continue

        name = card.css('[data-testid^="product-header-"]::text').get()
        if not name:
            continue

        relative_url = card.css(
            'a[data-trk-label="text-link_learn-more"]::attr(href)'
        ).get() or card.css('a[href*="/p/"]::attr(href)').get()
        if not relative_url:
            continue

        url = urljoin(base_url, relative_url)
        reviews_path = card.css('a[href*="/reviews/"]::attr(href)').get()
        reviews_url = urljoin(base_url, reviews_path) if reviews_path else url.rstrip("/") + "/reviews/"

        rating = review_count = None
        review_text = card.css('a[href*="/reviews/"]').xpath("string(.)").get()
        if review_text:
            m = re.search(r"^([\d.]+)", review_text.strip())
            if m:
                rating = float(m.group(1))
            m = re.search(r"\(([\d,]+)\)", review_text)
            if m:
                review_count = int(m.group(1).replace(",", ""))

        card_text = " ".join(t.strip() for t in card.css("::text").getall() if t.strip())
        rating_breakdown = {}
        for label, key in [
            ("Overall", "overall"),
            ("Ease of Use", "ease_of_use"),
            ("Customer Service", "customer_service"),
            ("Features", "features"),
            ("Value for Money", "value_for_money"),
        ]:
            m = re.search(rf"{re.escape(label)}\s+([\d.]+)", card_text)
            rating_breakdown[key] = float(m.group(1)) if m else None

        description = None
        for p in card.css("p"):
            text = "".join(p.css("::text").getall()).strip()
            if text and "features reviewers most value" not in text:
                description = text.split("Learn more about")[0].strip()
                break
        if not description:
            # another card layout keeps the description in the block around the "Learn more about" link
            block = card.css('a[data-trk-label="text-link_learn-more"]').xpath("..")
            text = " ".join(" ".join(block.xpath(".//text()").getall()).split())
            description = text.split("Learn more about")[0].strip() or None

        # the card lists every category feature; the ones the product lacks carry an "x" icon instead of a check
        features = [
            t.strip()
            for t in card.css('[data-testid="product-card-category-features"] .flex.items-center')
            .xpath("self::*[i[@aria-label='check']]/text()")
            .getall()
            if t.strip()
        ]

        # the product logo (a "shortlist badge" image can come before it); some logos are a relative link
        # to the site's image proxy, whose url parameter is the logo's own address
        logo = card.css('img[alt="product-logo"]::attr(src)').get() or card.css("img::attr(src)").get()
        if logo and "/_next/image?" in logo:
            logo = parse_qs(urlparse(logo).query).get("url", [logo])[0]

        products.append({
            "product_id": product_id_match.group(1),
            "name": name.strip(),
            "url": url,
            "reviews_url": reviews_url,
            "logo": logo,
            "rating": rating,
            "review_count": review_count,
            "rating_breakdown": rating_breakdown,
            "description": description,
            "features": features,
        })

    return products


def _get_total_pages(response: ScrapeApiResponse) -> int:
    href = response.selector.xpath('//a[.//i[@aria-label="chevron-line-right"]]/@href').get()
    if not href:
        return 1
    match = re.search(r"page=(\d+)", href)
    return int(match.group(1)) if match else 1


def _is_error_page(response: ScrapeApiResponse) -> bool:
    """True (and logged) when the site answered a page with an error status (e.g. 403): it has nothing to parse"""
    status = getattr(response, "upstream_status_code", None)  # failed requests come back as error objects
    if status is not None and status >= 400:
        log.error(f"skipping {response.config['url']}: the site answered HTTP {status}")
        return True
    return False


def _pages_to_scrape(total_pages: int, max_pages: int) -> int:
    if max_pages < 0:
        raise ValueError("max_pages must be 0 or greater")
    if max_pages == 0:
        return total_pages
    return min(max_pages, total_pages)


async def scrape_category(category: str, max_pages: int) -> CategoryResult:
    """Scrape category listings with pagination. Pass max_pages=0 to scrape all pages."""
    base_url = f"https://www.capterra.com/{category}/"
    log.info(f"scraping category page {base_url}")

    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(base_url, **BASE_CONFIG))
    products = parse_category_page(first_page)
    total_pages = _get_total_pages(first_page)
    print(f"total_pages: {total_pages}")
    pages_to_scrape = _pages_to_scrape(total_pages, max_pages)

    if pages_to_scrape > 1:
        log.info(
            f"scraping category pagination, remaining ({pages_to_scrape - 1}) more pages"
        )
        to_scrape = [
            ScrapeConfig(f"{base_url}?page={page}", **BASE_CONFIG)
            for page in range(2, pages_to_scrape + 1)
        ]
        async for response in SCRAPFLY.concurrent_scrape(to_scrape):
            if _is_error_page(response):
                continue
            try:
                products.extend(parse_category_page(response))
            except Exception as exc:
                log.error(f"failed to parse page: {exc}")

    log.success(f"scraped {len(products)} products from Capterra category '{category}'")
    return {
        "total_pages": total_pages,
        "products": products,
    }


def _parse_rating_value(card, testid: str) -> Optional[float]:
    """Extract the numeric rating value for a given data-testid rating element."""
    text = card.css(f'[data-testid="{testid}"] span:nth-child(2)::text').get()
    if text:
        try:
            return float(text.strip())
        except ValueError:
            pass
    return None


def parse_review_page(response: ScrapeApiResponse) -> List[Review]:
    """Parse product reviews from a Capterra review page."""
    sel = response.selector
    reviews = []
    locked = 0

    for card in sel.css("div[data-test-id='review-cards-container'] > div > div"):
        title = card.css("h3.font-semibold::text").get("").strip()
        if not title:
            # the container also holds elements that are not reviews and have no review title:
            # the pagination bar, an advisor banner and a locked review ("Unlock full review", needs a login)
            if "Unlock full review" in card.xpath("string(.)").get(""):
                locked += 1
            continue

        reviewer_texts = [
            t.strip()
            for t in card.xpath(
                './/div[contains(@class,"text-neutral-90") and contains(@class,"w-full")]//text()'
            ).getall()
            if t.strip()
        ]

        # the lines before "Used the software for:" are the name, the role and the industry;
        # a reviewer without a role or an industry has fewer lines, so never read past the marker
        usage_duration = None
        profile_texts = reviewer_texts
        for i, text in enumerate(reviewer_texts):
            if "used the software for" in text.lower():
                profile_texts = reviewer_texts[:i]
                if i + 1 < len(reviewer_texts):
                    usage_duration = reviewer_texts[i + 1]
                break

        name = profile_texts[0] if profile_texts else ""
        role = profile_texts[1] if len(profile_texts) > 1 else None
        industry = profile_texts[2] if len(profile_texts) > 2 else None

        avatar = card.css('img[data-testid="reviewer-profile-pic"]::attr(src)').get()

        date = card.css(".typo-0.text-neutral-90::text").get()

        likelihood_raw = card.css('progress[max="10"]::attr(value)').get()
        likelihood = int(likelihood_raw) if likelihood_raw else None

        ratings: ReviewRatings = {
            # the newer review cards show only the overall rating, under data-testid="rating"
            "overall": _parse_rating_value(card, "Overall Rating-rating") or _parse_rating_value(card, "rating"),
            "ease_of_use": _parse_rating_value(card, "Ease of Use-rating"),
            "features": _parse_rating_value(card, "Features-rating"),
            "value_for_money": _parse_rating_value(card, "Value for Money-rating"),
            "customer_service": _parse_rating_value(card, "Customer Service-rating"),
            "likelihood_to_recommend": likelihood,
        }

        # the overall comment is the paragraph of the "!mt-4" block; on the newer cards that block holds the
        # pros and cons, and the free text answers "What problem is <product> solving and how is that benefiting you?"
        review_body = card.xpath('.//div[contains(@class,"!mt-4")]/p[1]').xpath("string(.)").get()

        pros = cons = None
        space = "contains(concat(' ', normalize-space(@class), ' '), ' space-y-2 ')"
        for section in card.xpath(f".//*[{space}][not(.//*[{space}])]"):
            icon_title = section.css("title::text").get()
            if icon_title == "Positive icon":
                pros = section.css("p").xpath("string(.)").get()
            elif icon_title == "Negative icon":
                cons = section.css("p").xpath("string(.)").get()
            elif not review_body and "solving" in "".join(section.xpath(".//text()[not(ancestor::p)]").getall()):
                review_body = section.css("p").xpath("string(.)").get()

        reviews.append(
            Review(
                title=title,
                date=date.strip() if date else None,
                reviewer_name=name,
                reviewer_role=role,
                reviewer_industry=industry,
                reviewer_usage_duration=usage_duration,
                reviewer_avatar=avatar,
                ratings=ratings,
                review_body=review_body.strip() if review_body else None,
                pros=pros.strip() if pros else None,
                cons=cons.strip() if cons else None,
            )
        )

    if locked:
        log.info(f"skipped {locked} locked reviews (the page shows them only after a login)")
    return reviews


async def scrape_reviews(url: str, max_review_pages: int) -> ReviewResult:
    """Scrape paginated product reviews. Pass max_review_pages=0 to scrape all pages."""
    url = url.rstrip("/")
    if not url.endswith("/reviews"):
        url += "/reviews"
    url += "/"

    log.info(f"scraping reviews from {url}")
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    reviews = parse_review_page(first_page)
    total_pages = _get_total_pages(first_page)
    pages_to_scrape = _pages_to_scrape(total_pages, max_review_pages)

    if pages_to_scrape > 1:
        log.info(
            f"scraping reviews pagination, remaining ({pages_to_scrape - 1}) more pages"
        )
        to_scrape = [
            ScrapeConfig(f"{url}?page={page}", **BASE_CONFIG)
            for page in range(2, pages_to_scrape + 1)
        ]
        async for response in SCRAPFLY.concurrent_scrape(to_scrape):
            if _is_error_page(response):
                continue
            try:
                reviews.extend(parse_review_page(response))
            except Exception as exc:
                log.error(f"failed to parse reviews page: {exc}")

    log.success(f"scraped {len(reviews)} reviews from {url}")
    return {
        "total_pages": total_pages,
        "reviews": reviews,
    }
