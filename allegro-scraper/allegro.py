"""
This is an example web scraper for Allegro.pl used in scrapfly blog article:
https://scrapfly.io/blog/posts/how-to-scrape-allegro

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard
"""

import os
import json
import re
import urllib.parse
from pathlib import Path
from loguru import logger as log
from typing import List, Dict
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    # Allegro.pl requires Anti Scraping Protection bypass feature.
    # for more: https://scrapfly.io/docs/scrape-api/anti-scraping-protection
    "unblocker": True,
    "proxy_pool": "public_residential_pool",
    "render_js":True,
    "retry": True,
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def parse_search(result: ScrapeApiResponse) -> List[Dict]:
    """Parse Allegro search page for product listings"""
    # Find the main JSON data with search results
    search_meta_json = result.selector.xpath(
        '//script[@data-serialize-box-id and contains(text(), "searchMeta")]/text()'
    ).get()
    if not search_meta_json:
        log.error("Could not find searchMeta JSON")
        return {"products": [], "total_pages": 0}
    
    search_meta = json.loads(search_meta_json)
    last_page = search_meta.get("props", {}).get("searchMeta", {}).get("lastAvailablePage", 1)
    total_count = search_meta.get("props", {}).get("searchMeta", {}).get("totalCount", 0)
    # Find the product listing JSON
    listing_json = result.selector.xpath(
        '//script[contains(text(), "__listing_StoreState")]/text()'
    ).get()
    
    products = []
    if listing_json:
        listing_data = json.loads(listing_json)
        elements = listing_data.get("__listing_StoreState", {}).get("items", {}).get("elements", [])
        
        for item in elements:
            # Skip promoted/sponsored items (advertised products; the page lists them again as regular results)
            if item.get("context") in ("PROMOTED", "SPONSORED"):
                continue
            # banners in the results list (best price guarantee, assistant) are not offers
            if not item.get("eventData", {}).get("offer_id"):
                continue
                
            # Extract product data
            price_info = item.get("price", {})
            main_price = price_info.get("mainPrice", {}) if price_info else {}
            url = f"https://allegro.pl/oferta/{item.get('eventData', {}).get('offer_id', '')}"
            # Allegro Lokalnie offers are listed too, but they live on allegrolokalnie.pl: keep the page's own link
            if item.get("vendor") == "allegro_lokalnie" and item.get("url"):
                url = item["url"]

            products.append({
                "product_id": item.get("id", ""),
                "offer_id": item.get("eventData", {}).get("offer_id", ""),
                "title": item.get("alt", ""),
                "price": main_price.get("amount", ""),
                "currency": main_price.get("currency", "PLN"),
                "url": url,
                "image": item.get("mainThumbnail", ""),
                "seller": item.get("seller", {}).get("login", ""),
                "delivery_info": item.get("deliveryInfo", {}).get("text", "")
            })
    
    log.info(f"Parsed {len(products)} products from search page")
    data = {
        "products": products,
        "scraped_pages": 1,
        "products_count": len(products),
        "total_pages": last_page,
        "total_count": total_count,
    }
    return data

async def scrape_search(query: str, max_pages: int = 3, scrape_all_pages: bool = False) -> List[Dict]:
    """
    Scrape Allegro search pages for product listings

    Args:
        query: Search query string
        max_pages: Maximum number of pages to scrape (default: 3)
        scrape_all_pages: If True, scrape all available pages (overrides max_pages)
    """
    encoded_query = urllib.parse.quote(query)
    base_url = f"https://allegro.pl/listing?string={encoded_query}"
    log.info(f"scraping base url {base_url}")
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(base_url, **BASE_CONFIG))

    # Parse first page
    first_page_data = parse_search(first_page)
    search_results = first_page_data["products"]
    total_pages = first_page_data["total_pages"]
    log.info(f"Found {total_pages} total pages with {first_page_data['total_count']} total products")

    if scrape_all_pages:
        pages_to_scrape = total_pages
    else:
        pages_to_scrape = min(max_pages, total_pages)

    log.info(f"Scraping {pages_to_scrape - 1} additional pages (total: {pages_to_scrape})")
    scraped_pages = 1  # the first page
    if pages_to_scrape > 1:
        other_pages = [
            ScrapeConfig(f"{base_url}&p={page}", **BASE_CONFIG)
            for page in range(2, pages_to_scrape + 1)
        ]
        
        log.info(f"Scraping {len(other_pages)} additional pages")
        async for result in SCRAPFLY.concurrent_scrape(other_pages):
            if isinstance(result, ScrapflyError):
                log.error("ASP protection failed - skipping page")
                continue
            try:
                page_data = parse_search(result)
                search_results.extend(page_data["products"])
                scraped_pages += 1
            except Exception as e:
                log.error(f"Error parsing search page: {e}")
                continue
        log.success(f"Scraped {len(search_results)} total products from {scraped_pages} pages") 
    data = {
        "products": search_results,
        "scraped_pages": scraped_pages,
        "products_count": len(search_results),
        "total_pages": total_pages,
        "total_count": first_page_data["total_count"],
    }
    return data

def parse_product(result: ScrapeApiResponse) -> Dict:
    """Parse Allegro product page for product data"""
    sel = result.selector

    # pricing
    price_json = sel.xpath('//script[@data-serialize-box-id and contains(text(), "formattedPrice")]/text()').get()
    price_data = json.loads(price_json) if price_json else None
    if price_data is not None:
        price_data = {
            "formattedPrice": price_data.get("price", {}).get("formattedPrice", None),
            "formattedPriceParts": price_data.get("price", {}).get("formattedPriceParts", None),
            "currency": price_data.get("price", {}).get("currency", None),
            "coupon": price_data.get("coupon", None)
        }

    # images: the offer gallery lives under "galleryItems" (another box's "gallery" key holds review photos)
    gallery_images = None
    gallery_json = sel.xpath('//script[@data-serialize-box-id and contains(text(), "galleryItems")]/text()').get()
    gallery_data = json.loads(gallery_json) if gallery_json else None
    if gallery_data is not None:
        gallery_images = [item["thumbnail"] for item in gallery_data.get("galleryItems", []) if item.get("thumbnail")]

    # fallback to html parsing: gallery thumbnails
    if not gallery_images:
        gallery_images = sel.xpath('//*[@data-box-name="showoffer.gallery"]//img[contains(@src, "/s128/")]/@src').getall()

    # seller info
    seller_json = sel.xpath('//script[@data-serialize-box-id and contains(text(), "sellerName")]/text()').get()
    seller_data = json.loads(seller_json) if seller_json else {}

    # review data
    review_script = sel.xpath('//script[contains(text(), "aggregateRating")]/text()').get()
    review_data = json.loads(review_script) if review_script else None
    rating = review_data.get("aggregateRating", None) if review_data else None
    reviews = review_data.get("review", None) if review_data else None
    if reviews:
        normalized_reviews = []
        for review in reviews:
            rating_value = review.get("reviewRating", {}).get("ratingValue")
            normalized_reviews.append({
                "author": review.get("author", {}).get("name"),
                "rating": int(rating_value) if rating_value else None,
                "content": review.get("reviewBody"),
                "datePublished": review.get("datePublished"),
            })
        reviews = normalized_reviews

    # specifications
    specifications = []
    for spec_item in sel.xpath("//ul/li[b]"):
        key = spec_item.xpath(".//b/text()").get()
        value = spec_item.xpath("./text()").get()
        if key and value:
            specifications.append(
                {"key": key.strip().rstrip(":"), "value": value.strip()}
            )

    # shipping info
    shipping_price = None
    shipping_elem = sel.xpath('//button[@data-analytics-view-label="ShippingInfo"]//span/text()').get()
    if shipping_elem:
        shipping_text = shipping_elem.strip()
        # Extract just the price value
        price_match = re.search(r"(\d+[.,]\d+)", shipping_text)
        shipping_price = price_match.group(1) if price_match else None
    if not shipping_price:
        # the button now starts with the delivery date and the price comes in a later span,
        # e.g. "za 10,49 zł lub za 0 zł" or "za 0 zł": keep the first price, as a string like before ("10,49")
        shipping_spans = sel.xpath('//button[@data-analytics-view-label="ShippingInfo"]//span/text()').getall()
        price_match = re.search(r"za\s(\d+(?:[.,]\d+)?)\szł", " ".join(shipping_spans))
        shipping_price = price_match.group(1) if price_match else None

    # return policy
    return_elem = sel.xpath('//button[@data-analytics-view-label="TrustInfo"]//div/text()').get()
    return_policy = return_elem.strip() if return_elem else None

    # final product data
    smart_flag = re.search(r'"FreeboxOffer":\s*(true|false)', result.content)
    parsed_data = {
        "title": sel.xpath('//meta[@property="og:title"]/@content').get(""),
        "price": price_data,
        "images": gallery_images,
        "shipping_info": {
            "shipping_price": shipping_price if shipping_price else None,
            "return_policy": return_policy,
        },
        "rating": rating,
        "specifications": specifications, 
        "seller":{
            "name": seller_data.get("sellerName", None),
            "rating": seller_data.get("sellerRating", None),
            "isSuperSeller": seller_data.get("isSuperSeller", None),
            "url": seller_data.get("sellerListingUrl", None)
        },
        "reviews": reviews,
        # the offer's own Smart flag from the page data: the Smart logo is in the page header and the
        # recommendations of every page, so looking for the logo said True for every offer
        "allegro_smart_badge": smart_flag.group(1) == "true" if smart_flag else None,
    }

    return parsed_data


async def scrape_product(urls: list[str]) -> Dict:
    """scrape a single Allegro product"""
    product_config = {
        **BASE_CONFIG,
        "cache": False,
        "rendering_wait": 5000,
        "wait_for_selector": '//script[@data-serialize-box-id and contains(text(), "formattedPrice")]',
    }
    to_scrape = [ScrapeConfig(url, **product_config) for url in urls]
    data = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        try:
            data.append(parse_product(response))
        except Exception as e:
            log.error(f"Error parsing Allegro product: {e}")
            continue
    log.success(f"scraped {len(data)} products from product pages")
    return data
