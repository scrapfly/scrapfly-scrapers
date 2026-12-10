"""
This is an example web scraper for g2.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import re
import math
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError
from typing import Dict, List, Literal
from loguru import logger as log
from urllib.parse import urljoin

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass G2 web scraping blocking
    "unblocker": True,
    "render_js"  : True,
    "proxy_pool" : "public_residential_pool"
}


def parse_search_page(response: ScrapeApiResponse):
    """Parse company data from search pages with updated selectors."""
    try:
        selector = response.selector
    except Exception as e:
        print(f"Failed to create selector: {e}")
        return {"search_data": [], "total_pages": 0}

    data = []

    # Extract total results count
    total_results_text = selector.xpath("//span[normalize-space(text())='Products']/following-sibling::span[1]/text()").get()
    if not total_results_text:
        # the redesigned page shows the count next to its heading: "Search results for <query> (12133)"
        total_results_text = selector.xpath("//*[@id='main']/h1/following-sibling::*[1]/text()").get()
    total_results_match = re.search(r"\((\d+)\)", (total_results_text or "").replace(",", ""))
    total_results = int(total_results_match.group(1)) if total_results_match else 0

    _search_page_size = 20
    total_pages = math.ceil(total_results / _search_page_size) if total_results else 0
    # the count can be above what the site pages through (e.g. 607 pages while the last page link is ?page=400)
    last_page = max(map(int, selector.xpath("//a[contains(@href, '/search?')]/@href").re(r"[?&]page=(\d+)")), default=0)
    if last_page and total_pages > last_page:
        total_pages = last_page

    # Main selector for each product card
    for result in selector.xpath("//section[.//a[contains(@href, '/products/')]]"):
        name = result.xpath(".//div[contains(@class, 'elv-text-lg')]/text()").get()

        relative_link = result.xpath(".//div[contains(@class, 'elv-text-lg')]/parent::a/@href").get()
        link = urljoin(response.request.url, relative_link)

        image = result.xpath(".//img[@alt='Product Avatar Image']/@src").get()

        raw_rate = result.xpath(".//span[contains(@class, 'elv-star-wrapper__desc__rating')]/text()").get()
        rate = float(raw_rate.split("/")[0]) if raw_rate else None

        raw_reviews = result.xpath(".//span[contains(@class, 'elv-star-wrapper__desc__count')]/text()").get()
        reviews_number = int(raw_reviews.strip("()").replace(",", "")) if raw_reviews else None

        description_parts = result.xpath(".//div[div[contains(text(), 'Product Description')]]/p//text()").getall()
        if not description_parts:
            # redesigned card: the description is a clamped text block without a "Product Description" label
            description_parts = result.xpath(".//div[contains(@class, 'elv-line-clamp')]//text()").getall()
        description = "".join(description_parts).strip() if description_parts else None

        categories = result.css("a[data-controller=elv--chip-controller] div::text").getall()
        if not categories:
            # redesigned card: the category is a plain link next to the rating
            categories = result.xpath(".//a[contains(@href, '/categories/')]/text()").getall()

        if not name:
            continue

        data.append(
            {
                "name": name.strip() if name else None,
                "link": link,
                "image": image,
                "rate": rate,
                "reviewsNumber": reviews_number,
                "description": description if description else None,
                "categories": [cat.strip() for cat in categories],
            }
        )

    return {"search_data": data, "total_pages": total_pages}


async def scrape_search(url: str, max_scrape_pages: int = None) -> List[Dict]:
    """scrape company listings from search pages"""
    log.info(f"scraping search page {url}")
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    data = parse_search_page(first_page)
    search_data = data["search_data"]
    total_pages = data["total_pages"]

    # get the total number of pages to scrape
    if max_scrape_pages and max_scrape_pages < total_pages:
        total_pages = max_scrape_pages

    # scrape the remaining search pages concurrently and remove the successful request URLs
    log.info(f"scraping search pagination, remaining ({total_pages - 1}) more pages")
    remaining_urls = [url + f"&page={page_number}" for page_number in range(2, total_pages + 1)]
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in remaining_urls]
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        # a failed request comes back as an error object: say so clearly and keep the pages that loaded
        if isinstance(response, ScrapflyError):
            log.error(f"failed to scrape a search page, its results are missing from the result: {response}")
            continue
        try:
            data = parse_search_page(response)
            search_data.extend(data["search_data"])
            # remove the successful requests from the URLs list
            remaining_urls.remove(response.context["url"])
        except Exception as e:  # catch any exception
            log.error(f"Error encountered: {e}")
            continue

    return search_data


def join_paragraphs(paragraphs) -> str:
    """join the <p> paragraphs of a review answer, with a line break where the page leaves none between them"""
    text = ""
    for paragraph in paragraphs:
        part = "".join(paragraph.xpath(".//text()").getall())
        if text and part and not text[-1].isspace() and not part[0].isspace():
            text += "\n\n"
        text += part
    return text


def parse_review_page(response: ScrapeApiResponse):
    """parse reviews data from G2 company pages"""
    selector = response.selector

    total_reviews_text = selector.xpath("//a[contains(@href, '/reviews#reviews') and contains(text(), 'reviews')]/text()").get()
    if total_reviews_text:
        total_reviews = int(total_reviews_text.split()[2].replace(",", ""))  # "See all 13,880 Notion reviews"
        # Updated: The page now shows 10 reviews, not 25
        _review_page_size = 10
        total_pages = math.ceil(total_reviews / _review_page_size)
    else:
        total_reviews = None
        total_pages = 0

    data = []
    # main review container selector, scoped to the reviews section's article cards;
    # the reviews_and_filters fragment (pages 2+) has the same article cards without the section
    for review in selector.xpath("//section[@id='reviews']//article") or selector.xpath("//article"):
        author_container = review.xpath(".//div[contains(@class, 'avatar')]/parent::a/following-sibling::div[1]")
        if not author_container:
            # anonymous reviewers ("Verified User in <industry>") have no profile link around the avatar
            author_container = review.xpath(".//div[contains(@class, 'avatar')]/following-sibling::div[1]")
        author_name = author_container.xpath(
            ".//div[contains(@class, 'elv-text-base') and contains(@class, 'elv-font-bold')]/text()"
        ).get()
        author_profile = review.xpath(".//div[contains(@class, 'avatar')]/parent::a/@href").get()

        # Author details have a new, less structured format
        author_details = author_container.xpath(".//div[contains(@class, 'elv-text-subtle')]/text()").getall()
        # anonymous reviewers have no position: their only detail is the company size ("... emp.")
        author_position = author_details[0] if author_details and "emp." not in author_details[0] else None
        author_company_size = next((detail for detail in author_details if "emp." in detail), None)

        # selector for review tags
        review_tags = review.xpath(
            ".//div[contains(@class, 'gap-3') and contains(@class, 'flex-wrap')]//label/text()"
        ).getall()
        if not review_tags:
            # since 2026-11-30 the tags are status badges; the review date is a badge too, right after its meta tag
            review_tags = review.xpath(
                ".//span[contains(@class, 'elv-status-badge') and not(preceding-sibling::meta)]"
                "//span[contains(@class, 'elv-status-badge__label')]/text()"
            ).getall()

        review_date = review.xpath(".//span[contains(@class, 'elv-status-badge')]/preceding-sibling::meta[1]/@content").get()
        date_block = review.xpath(".//div[div[contains(text(), 'Originally submitted')]]")
        if date_block:
            # updated reviews show "Updated <date>" and "Originally submitted <date>" in the header, with two meta tags
            # (update date, then original date): keep the original date, and the update date as a tag like before
            # (the "Updated <date>" text is a label until 2026-11-29, a status badge since 2026-11-30)
            review_date = date_block.xpath("./meta[last()]/@content").get()
            labels = date_block.xpath(".//label/text() | .//span[contains(@class, 'elv-status-badge__label')]/text()")
            review_tags = [label.replace("Updated", "", 1).strip() for label in labels.getall()] + review_tags
        # selector for review rate using the star rating widget
        raw_review_rate = review.xpath(".//span[contains(@class, 'elv-star-wrapper__desc__rating')]/text()").get()
        review_rate = raw_review_rate.split("/")[0] if raw_review_rate else None
        review_title = review.xpath(
            ".//div[contains(@class, 'elv-text-lg') and contains(@class, 'elv-font-bold')]/text()"
        ).get()

        # selectors for review likes and dislikes: a <div> heading followed by the <p> paragraphs on the first page;
        # the reviews fragment of the following pages (since 2026-12-08) has an <h4> heading and the paragraphs
        # inside a "Show More" box
        review_likes_parts = review.xpath(
            ".//section[*[self::div or self::h4][contains(text(), 'What do you like best')]]//p"
        )
        review_likes = (
            join_paragraphs(review_likes_parts).replace("Review collected by and hosted on G2.com.", "").strip()
        )

        review_dislikes_parts = review.xpath(
            ".//section[*[self::div or self::h4][contains(text(), 'What do you dislike')]]//p"
        )
        review_dislikes = (
            join_paragraphs(review_dislikes_parts).replace("Review collected by and hosted on G2.com.", "").strip()
        )

        data.append(
            {
                "author": {
                    "authorName": author_name.strip() if author_name else None,
                    "authorProfile": author_profile,
                    "authorPosition": (author_position.strip() if author_position else None),
                    "authorCompanySize": (author_company_size.strip() if author_company_size else None),
                },
                "review": {
                    "reviewTags": [tag.strip() for tag in review_tags if tag.strip()],
                    "reviewData": review_date,
                    "reviewRate": float(review_rate) if review_rate else None,
                    "reviewTitle": (review_title.replace('"', "").strip() if review_title else None),
                    "reviewLikes": review_likes,
                    "reviewDislikes": review_dislikes,
                },
            }
        )

    return {"total_pages": total_pages, "reviews_data": data}


async def scrape_reviews(url: str, max_review_pages: int = None) -> List[Dict]:
    """scrape company reviews from G2 review pages"""
    log.info(f"scraping first review page from company URL {url}")
    # Enhanced config
    enhanced_config = {
        **BASE_CONFIG,
        "auto_scroll": True,
        "wait_for_selector": "//section[@id='reviews']//article",
    }
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **enhanced_config))
    data = parse_review_page(first_page)
    reviews_data = data["reviews_data"]
    total_pages = data["total_pages"]

    # get the number of total review pages to scrape
    if max_review_pages and max_review_pages < total_pages:
        total_pages = max_review_pages

    # scrape the remaining review pages: the site answers "?page=N" on the page URL with the first page again,
    # so the following pages are read from the reviews fragment the page itself loads (no rendering needed)
    log.info(f"scraping reviews pagination, remaining ({total_pages - 1}) more pages")
    remaining_urls = [url.rstrip("/") + f"_and_filters?page={page_number}" for page_number in range(2, total_pages + 1)]
    to_scrape = [ScrapeConfig(url, **{**BASE_CONFIG, "render_js": False}) for url in remaining_urls]
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        # a failed request comes back as an error object: say so clearly and keep the pages that loaded
        if isinstance(response, ScrapflyError):
            log.error(f"failed to scrape a reviews page, its reviews are missing from the result: {response}")
            continue
        try:
            data = parse_review_page(response)
            reviews_data.extend(data["reviews_data"])
        except Exception as e:  # catch any exception
            log.error(f"Error encountered: {e}")
            continue

    log.success(f"scraped {len(reviews_data)} company reviews from G2 review pages with the URL {url}")
    return reviews_data


def parse_alternatives(response: ScrapeApiResponse):
    """parse G2 alternative pages"""
    try:
        selector = response.selector
    except:
        return []
    
    data = []
    
    # The correct selector for individual product cards
    for ranking, alt in enumerate(selector.xpath("//div[@data-ordered-events-item='products']"), start=1):
        # Check for sponsored content - skip it
        sponsored = alt.xpath(".//span[text()='Sponsored']").get()
        if sponsored:
            continue
            
        # Extract product name
        name = alt.xpath(".//div[contains(@class, 'elv-text-lg') and contains(@class, 'elv-font-bold')]/text()").get()
        
        # Extract product link
        link = alt.xpath(".//a[contains(@href, '/products/')]/@href").get()
        if link and not link.startswith('http'):
            link = f"https://www.g2.com{link}"
            
        # Extract rating and number of reviews
        rating_text = alt.xpath(".//span[contains(@class, 'elv-star-wrapper__desc__rating')]/text()").get()
        reviews_text = alt.xpath(".//span[contains(@class, 'elv-star-wrapper__desc__count')]/text()").get()
        
        # Clean up the reviews count
        number_of_reviews = None
        if reviews_text:
            # Remove parentheses and commas, then convert to int
            clean_reviews = reviews_text.strip('()').replace(',', '')
            try:
                number_of_reviews = int(clean_reviews)
            except ValueError:
                pass
                
        # Clean up rating
        rate = None
        if rating_text:
            try:
                rate = float(rating_text.split('/')[0])
            except (ValueError, IndexError):
                pass
        
        # Extract description
        description = alt.xpath(".//p[contains(@class, 'elv-text-default')]/text()").get()
        
        # Only add if we have at least a name
        if name:
            data.append({
                "name": name.strip(),
                "link": link,
                "ranking": ranking,
                "numberOfReviews": number_of_reviews,
                "rate": rate,
                "description": description.strip() if description else None,
            })
    
    return data

async def scrape_alternatives(
    product: str,
    alternatives: Literal["small-business", "mid-market", "enterprise"] = "",
) -> Dict:
    """scrape product alternatives from G2 alternative pages"""
    # the default alternative is top 10, which takes to argument
    url = f"https://www.g2.com/products/{product}/competitors/alternatives/{alternatives}"
    data = []
    try:
        response = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
        data = parse_alternatives(response)
    except Exception as e:
        log.error(f"An exception occurred during scraping: {e}")

    log.success(f"Scraped {len(data)} company alternatives from G2 alternative pages")
    return data
