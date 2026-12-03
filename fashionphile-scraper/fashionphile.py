"""
This is an example web scraper for fashionphile.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
from typing import Dict, List
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from pathlib import Path
from loguru import logger as log
import re
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass fashionphile.com web scraping blocking
    "unblocker": True,  # previously "asp", still accepted as an alias
    # set the proxy country to US
    "country": "US",
    "render_js": True,
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def convert_to_json_urls(urls):
    converted = []
    for url in urls:
        # Replace '/p/' with '/products/' and add '.json' at the end
        new_url = url.replace("/p/", "/products/") + ".json"
        converted.append(new_url)
    return converted


async def scrape_products(urls: List[str]) -> List[Dict]:
    """
    Scrape product data from Fashionphile product pages using the product API.
    """
    urls = convert_to_json_urls(urls)
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    products = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        # Extract just the product data from the JSON content
        content = response.result['result']['content']
        product_data = json.loads(content)['product']
        products.append(product_data)
        log.success(f"scraped {len(products)} product listings from product pages")
    return products


def parse_price(price_text: str) -> int:
    if not price_text:
        return 0
    # Remove $ and commas, convert to int
    return int(re.sub(r'[$,]', '', price_text.strip()))


def extract_product_from_card(card_selector) -> Dict:
    """Extract product data from a product card HTML element"""
    
    # Get product ID from data attribute
    product_id = card_selector.css('::attr(data-product-id)').get('')
    
    # Get brand name
    brand_name = card_selector.css('.fp-card__vendor::text').get('').strip()
    
    # Get product name
    product_name = card_selector.css('.fp-card__link__product-name::text').get('').strip()
    
    # Get condition
    condition = card_selector.css('.fp-condition::text').get('').strip()
        
    # Get prices
    regular_price_text = card_selector.css('.price-item--regular::text').get('').strip()
    sale_price_text = card_selector.css('.price-item--sale.price-item--last::text').get('').strip()
    
    # If no sale price, use regular price as final price
    if sale_price_text:
        price_text = sale_price_text
    elif regular_price_text:
        price_text = regular_price_text
    else:
        # Fallback: try to find any price
        price_text = card_selector.css('.price-item::text').get('$0').strip()
    
    price = parse_price(price_text)
    
    # Calculate discounted price
    if regular_price_text and sale_price_text:
        regular = parse_price(regular_price_text)
        discounted_price = regular - price
    else:
        discounted_price = 0
    

    # Build result matching search_schema
    result = {
        "brand_name": brand_name,
        "product_name" : product_name,
        "condition": condition,
        "discounted_price": discounted_price,
        "price": price,
        "id": int(product_id) if product_id else 0
    }
    
    return result


def page_url(url: str, page: int) -> str:
    """url with its page parameter set to page, the other parameters kept"""
    parsed = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "page"]
    return urlunparse(parsed._replace(query=urlencode(query + [("page", page)])))


async def scrape_search(url: str, max_pages: int = 10) -> List[Dict]:
    # Scrape first page
    result_first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG, wait_for_selector='.fp-algolia-product-card'))
    selector = result_first_page.selector
    
    # Find all product cards
    product_cards = selector.css('.fp-algolia-product-card')
    log.info(f"found {len(product_cards)} products on first page")
    
    # Extract data from each card
    results = []
    for card in product_cards:
        try:
            product_data = extract_product_from_card(card)
            results.append(product_data)
        except Exception as e:
            log.warning(f"failed to extract product: {e}")
            continue
    
    # Find total pages from pagination
    pagination_href = selector.css('.ais-Pagination-item--lastPage a::attr(href)').get('')
    if pagination_href:
        match = re.search(r'page=(\d+)', pagination_href)
        if match:
            total_pages = int(match.group(1))
        else:
            total_pages = 1
    else:
        total_pages = 1
    
    if max_pages and max_pages < total_pages:
        total_pages = max_pages
    
    log.info(f"total pages: {total_pages}")
    
    # Scrape remaining pages
    if total_pages > 1:
        log.info(f"scraping pagination ({total_pages-1} more pages)")
        
        # Build URLs for remaining pages (the search's own filters and sort kept)
        to_scrape = []
        for page in range(2, total_pages + 1):
            # wait for the product cards like on the first page: without it a page is sometimes captured
            # while it still shows loading placeholders, and gives no products
            config = ScrapeConfig(page_url(url, page), **BASE_CONFIG, wait_for_selector=".fp-algolia-product-card")
            to_scrape.append(config)
        
        # Scrape concurrently
        async for result in SCRAPFLY.concurrent_scrape(to_scrape):
            if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
                log.error(f"skipping a page that could not be scraped: {result}")
                continue
            product_cards = result.selector.css('.fp-algolia-product-card')
            
            for card in product_cards:
                try:
                    product_data = extract_product_from_card(card)
                    results.append(product_data)
                except Exception as e:
                    log.warning(f"failed to extract product: {e}")
                    continue
    
    log.info(f"scraped {len(results)} product listings from search pages")
    return results