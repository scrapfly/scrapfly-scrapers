"""
This is an example web scraper for Aliexpress.com used in scrapfly blog article:
https://scrapfly.io/blog/how-to-scrape-aliexpress/

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import json
import math
import os

from loguru import logger as log
from typing import Dict, List, TypedDict
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from scrapfly import ScrapeApiResponse, ScrapeConfig, ScrapflyClient, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # Aliexpress.com requires Anti Scraping Protection bypass feature.
    # for more: https://scrapfly.io/docs/scrape-api/anti-scraping-protection
    "unblocker": True,  # previously "asp", still accepted as an alias
    "country": "US",
    # aliexpress returns differnt results based on localization settings
    # apply localization settings from the browser and then copy the aep_usuc_f cookie from devtools
    "headers": {
        "cookie": "aep_usuc_f=site=glo&province=&city=&c_tp=USD&region=US&b_locale=en_US&ae_u_p_s=2"
    }
}


def add_or_replace_url_parameters(url: str, **params):
    """adds url parameters or replaces them with new values"""
    parsed_url = urlparse(url)
    query_params = dict(parse_qsl(parsed_url.query))
    query_params.update(params)
    updated_url = parsed_url._replace(query=urlencode(query_params))
    return urlunparse(updated_url)


def extract_search(result: ScrapeApiResponse) -> Dict:
    """extract json data from search page"""
    # find script with page data in it
    script_with_data = result.selector.xpath('//script[contains(.,"_init_data_=")]')
    # select page data from javascript variable in script tag using regex
    data = json.loads(script_with_data.re(r"_init_data_\s*=\s*{\s*data:\s*({.+}) }")[0])
    return data["data"]["root"]["fields"]


def parse_search(result: ScrapeApiResponse):
    """Parse search page response for product preview results"""
    data = extract_search(result)
    return data["mods"]["itemList"]["content"]


async def scrape_search(url, max_pages: int = 60):
    """Scrape all search results and return parsed search result data"""
    log.info("scraping search url {}", url)
    # scrape first search page and find total result count
    first_page_result = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    _first_page_data = extract_search(first_page_result)
    page_size = _first_page_data["pageInfo"]["pageSize"]
    total_pages = int(math.ceil(_first_page_data["pageInfo"]["totalResults"] / page_size))
    if total_pages > max_pages:
        total_pages = max_pages

    # scrape remaining pages concurrently
    product_previews = parse_search(first_page_result)
    log.info("search {} found {} pages", url, total_pages)
    other_pages = [
        ScrapeConfig(add_or_replace_url_parameters(first_page_result.context["url"], page=page), **BASE_CONFIG)
        for page in range(2, total_pages + 1)
    ]
    async for result in SCRAPFLY.concurrent_scrape(other_pages):
        if not isinstance(result, ScrapflyError):
            product_previews.extend(parse_search(result))
        else:
            log.error(f"failed to scrape {result.api_response.config['url']}, got: {result.message}")
    log.info("search {} scraped {} results", url, len(product_previews))
    return product_previews


class Product(TypedDict):
    info: Dict
    pricing: Dict
    specifications: List[Dict]
    shipping: Dict
    faqs: List[Dict]
    seller: Dict
    reviewData: Dict

def _parse_count(text):
    """Parse count strings like '100K', '1M', '1,000+', 'similar items', etc."""
    if not text:
        return 0
    text = text.replace(" sold", "").replace(" available", "").replace(",", "").replace("+", "").strip()
    text = text.split()[0] if text else ""
    
    if not text:
        return 0
    multiplier = 1
    if text[-1] in "KM":  # "3K+ sold" -> 3000
        multiplier = {"K": 1000, "M": 1000000}[text[-1]]
        text = text[:-1]
    try:
        return round(float(text) * multiplier)
    except (ValueError, TypeError):
        return 0
    

def parse_product(result: ScrapeApiResponse) -> Product:
    """parse product HTML page for product data"""
    selector = result.selector
    if not selector.xpath("//h1[@data-pl]"):
        # sometimes only the image gallery of the page is drawn and the rest of the product stays empty
        raise ValueError(f"aliexpress.com returned a product page without product data: {result.context['url']}")
    reviews = selector.xpath("//a[contains(@class,'reviewer--reviews')]/text()").get()
    rate = selector.xpath("//div[contains(@class,'rating--wrap')]/div").getall()
    sold_count = selector.xpath("//a[contains(@class, 'reviewer--sliderItem')]//span[contains(text(), 'sold')]/text()").get()
    if not sold_count:
        # current markup: <span class="reviewer--sold--...">47 sold</span>
        sold_count = selector.xpath("//span[contains(@class,'reviewer--sold')][contains(text(), 'sold')]/text()").get()
    available_count = selector.xpath("//div[contains(@class,'quantity--info')]/div/span/text()").get()
    
    info = {
        "name": selector.xpath("//h1[@data-pl]/text()").get(),
        "productId": int(result.context["url"].split("item/")[-1].split(".")[0]),
        "link": result.context["url"],
        # the image slider can list a picture more than once: keep each one once, in page order
        "media": list(dict.fromkeys(selector.xpath("//div[contains(@class,'slider--img')]/img/@src").getall())),
        "rate": len(rate) if rate else None,
        "reviews": int(reviews.replace(" Reviews", "")) if reviews else None,
        "soldCount": _parse_count(sold_count),
        "availableCount": _parse_count(available_count)
    }
    price = selector.xpath("//span[contains(@class,'price-default--current')]/text()").get()
    original_price = selector.xpath("//span[contains(@class,'price-default--original')]//text()").get()
    discount = selector.xpath("//span[contains(@class,'price--discount')]/text()").get()
    if not discount:
        # current markup: <span class="price-default--discount--...">20% off</span>
        discount = selector.xpath("//span[contains(@class,'price-default--discount')]//text()").get()
    pricing = {
        "priceCurrency": "USD $",        
        # prices of 1,000 and more carry a thousands separator ("$1,566.69")
        "price": float(price.split("$")[-1].replace(",", "")) if price else None, # for US localization
        "originalPrice": float(original_price.split("$")[-1].replace(",", "")) if original_price else "No discount",
        "discount": discount if discount else "No discount",
    }
    delivery = selector.xpath("(//div[@class='dynamic-shipping']//strong/text())[2]").get()
    specifications = []
    for i in selector.xpath("//div[contains(@class,'specification--prop')]"):
        specifications.append({
            "name": i.xpath(".//div[contains(@class,'specification--title')]/span/text()").get(),
            "value": i.xpath(".//div[contains(@class,'specification--desc')]/span/text()").get()
        })
    faqs = []
    for i in selector.xpath("//div[@class='ask-list']/ul/li"):
        faqs.append({
            "question": i.xpath(".//p[@class='ask-content']/span/text()").get(),
            # the answer text now sits in a span inside the paragraph, the old place is kept as first choice
            "answer": i.xpath(".//ul[@class='answer-box']/li/p/text()").get()
            or i.xpath(".//ul[@class='answer-box']/li/p[@class='answers-content']/span/text()").get(),
        })

    return {
        "info": info,
        "pricing": pricing,
        "specifications": specifications,
        "delivery": delivery,
        "faqs": faqs
    }


async def scrape_product(url: str) -> List[Product]:
    """scrape aliexpress products by id"""
    log.info("scraping product: {}", url)
    result = await SCRAPFLY.async_scrape(ScrapeConfig(
        url, **BASE_CONFIG, render_js=True, proxy_pool="public_residential_pool", auto_scroll=True
    ))    
    data = parse_product(result)
    log.success("successfully scraped product: {}", url)    
    return data


def parse_review_page(result: ScrapeApiResponse):
    data = json.loads(result.content)["data"]
    return {
        "max_pages": data["totalPage"],
        "reviews": data["evaViewList"],
        "evaluation_stats": data["productEvaluationStatistic"]
    }


async def scrape_product_reviews(product_id: str, max_scrape_pages: int = None):
    """scrape all reviews of aliexpress product"""

    def scrape_config_for_page(page):
        url = f"https://feedback.aliexpress.com/pc/searchEvaluation.do?productId={product_id}&lang=en_US&country=US&page={page}&pageSize=10&filter=all&sort=complex_default"
        return ScrapeConfig(
            url
        )

    # scrape first page of reviews and find total count of review pages
    first_page_result = await SCRAPFLY.async_scrape(scrape_config_for_page(1))
    data = parse_review_page(first_page_result)
    max_pages = data["max_pages"]

    if max_scrape_pages and max_scrape_pages < max_pages:
        max_pages = max_scrape_pages

    # create scrape configs for other pages and scrape them concurrently
    log.info(f"scraping reviews pagination of product {product_id}, {max_pages - 1} pages remaining")
    to_scrape = [scrape_config_for_page(page) for page in range(2, max_pages + 1)]
    # a review page can list again reviews that an earlier page already had: keep each review once
    seen = {review["evaluationId"] for review in data["reviews"]}
    async for result in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        for review in parse_review_page(result)["reviews"]:
            if review["evaluationId"] not in seen:
                seen.add(review["evaluationId"])
                data["reviews"].append(review)
    log.success(f"scraped {len(data['reviews'])} from review pages")
    data.pop("max_pages")
    return data


def parse_category_page(response: ScrapeApiResponse):
    """Parse category page response for product preview results"""
    selector = response.selector
    script_data = selector.xpath('//script[contains(.,"_init_data_=")]')
    json_data = json.loads(script_data.re(r"_init_data_\s*=\s*{\s*data:\s*({.+}) }")[0])
    json_data = json_data['data']['root']['fields']
    product_data = json_data['mods']['itemList']['content']
    total_results = json_data['pageInfo']['totalResults']
    page_size = json_data['pageInfo']['pageSize']
    total_pages = int(math.ceil(total_results / page_size))
    return {
        'product_data': product_data,
        'total_pages': total_pages
    }


async def find_aliexpress_products(url: str, max_pages: int) -> List[Dict]:
    """Find Aliexpress products from category pages"""
    log.info(f"finding products from category page: {url}")
    first_page_result = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    first_page_data = parse_category_page(first_page_result)
    all_product_data = first_page_data['product_data']
    total_pages = first_page_data['total_pages']
    # all pages when no page count is given, and never more pages than the category has
    max_pages = min(max_pages or total_pages, total_pages)
    log.info('found {} pages, but only scraping {} pages'.format(total_pages, max_pages))

    remaining_pages = [
        ScrapeConfig(add_or_replace_url_parameters(url, page=page), **BASE_CONFIG)
        for page in range(2, max_pages + 1)
    ]

    async for result in SCRAPFLY.concurrent_scrape(remaining_pages):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        product_data = parse_category_page(result)['product_data']
        all_product_data.extend(product_data)
    
    log.success(f"discovered {len(all_product_data)} products from {url}")
    return all_product_data