"""
This is an example web scraper for Ebay.com used in scrapfly blog article:
https://scrapfly.io/blog/how-to-scrape-ebay/

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import json
import math
import os
import re
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from nested_lookup import nested_lookup
from loguru import logger as log
from scrapfly import ScrapeApiResponse, ScrapeConfig, ScrapflyClient, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    # Ebay.com requires Anti Scraping Protection bypass feature.
    # for more: https://scrapfly.io/docs/scrape-api/anti-scraping-protection
    "unblocker": True,
    "country": "FR",  # change country for geo details like currency and shipping
    "lang": ["en-US"],
}


def _find_json_objects(text: str, decoder=json.JSONDecoder()):
    """Find JSON objects in text, and generate decoded JSON data"""
    pos = 0
    while True:
        match = text.find("{", pos)
        if match == -1:
            break
        try:
            result, index = decoder.raw_decode(text[match:])
            yield result
            pos = match + index
        except ValueError:
            pos = match + 1


def parse_variants(result: ScrapeApiResponse) -> dict:
    """
    Parse variant data from Ebay's listing page of a product with variants.
    This data is located in a js variable MSKU hidden in a <script> element.
    """
    script = result.selector.xpath('//script[contains(., "MSKU")]/text()').get()
    if not script:
        return []
    all_data = list(_find_json_objects(script))
    msku_data = nested_lookup("MSKU", all_data)
    if not msku_data:
        return []  # No variants found for this product
    data = msku_data[0]

    # First retrieve names for all selection options (e.g. Model, Color)
    selection_names = {}
    for menu in data["selectMenus"]:
        for id_ in menu["menuItemValueIds"]:
            selection_names[id_] = menu["displayLabel"]
    # example selection name entry:
    # {0: 'Model', 1: 'Color', ...}

    # Then, find all selection combinations:
    selections = []
    for v in data["menuItemMap"].values():
        selections.append(
            {
                "name": v["valueName"],
                "variants": v["matchingVariationIds"],
                "label": selection_names[v["valueId"]],
            }
        )
    # example selection entry:
    # {'name': 'Gold', 'variants': [662315637181, 662315637177, 662315637173], 'label': 'Color'}

    # Build ordered unique image list from URLs embedded in the MSKU script block
    seen_ids: dict = {}
    for url in re.findall(r"https://i\.ebayimg\.com/images/g/[^\"]+", script):
        m = re.search(r"images/g/([^/]+)/", url)
        if m:
            img_id = m.group(1)
            if img_id not in seen_ids:
                seen_ids[img_id] = f"https://i.ebayimg.com/images/g/{img_id}/s-l1600.jpg"
    ordered_images = list(seen_ids.values())
    
    pic_index_map = data.get("menuItemPictureIndexMap", {})
    variant_images: dict = {}
    for idx_str, img_indices in pic_index_map.items():
        menu_item = data["menuItemMap"].get(idx_str, {})
        imgs = [ordered_images[i] for i in img_indices if i < len(ordered_images)]
        for vid in menu_item.get("matchingVariationIds", []):
            variant_images.setdefault(str(vid), []).extend(imgs)
            
    
    # Finally, extract variants and apply selection details to each
    results = []
    variant_data = nested_lookup("variationsMap", data)[0]
    for id_, variant in variant_data.items():
        item: dict = {"id": id_}
        for selection in selections:
            if int(id_) in selection["variants"]:
                item[selection["label"]] = selection["name"]
        price_val = variant["binModel"]["price"]["value"]
        item["price_original"] = price_val.get("convertedFromValue", price_val.get("value"))
        item["price_original_currency"] = price_val.get("convertedFromCurrency", price_val.get("currency"))
        item["price_converted"] = price_val.get("value")
        item["price_converted_currency"] = price_val.get("currency")
        qty = variant.get("quantity", {})
        item["out_of_stock"] = qty.get("outOfStock", True)
        if not item["out_of_stock"]:
            validations = qty.get("quantityInput", {}).get("validations", [])
            max_val = next(
                (v.get("maxValue") for v in validations if v.get("_type") == "NumberValidation"),
                None,
            )
            item["quantity_available"] = int(max_val) if max_val is not None else None
        item["images"] = variant_images.get(id_, [])
        results.append(item)
    # example variant entry:
    # {
    #     'id': '477101697616',
    #     'Color': 'Deep Blue',
    #     'price_original': 2199,
    #     'price_original_currency': 'USD',
    #     'price_converted': 2199,
    #     'price_converted_currency': 'USD',
    #     'out_of_stock': False
    #     'quantity_available': 10,
    #     'images': ['https://i.ebayimg.com/images/g/3QMAAeSwqdxo1XOt/s-l1600.jpg', 'https://i.ebayimg.com/images/g/3QMAAeSwqdxo1XOt/s-l1600.jpg']
    # }
    return results


def parse_product(result: ScrapeApiResponse):
    """Parse Ebay's product listing page for core product data"""
    sel = result.selector
    css_join = lambda css: "".join(sel.css(css).getall()).strip()  # join all selected elements
    css = lambda css: sel.css(css).get("").strip()  # take first selected element and strip of leading/trailing spaces

    item = {}
    item["url"] = css('link[rel="canonical"]::attr(href)')
    if "/itm/" not in item["url"]:
        # the page can come back without the listing ("Oops! Looks like we're having trouble connecting to our server")
        raise ValueError(f"ebay.com answered {result.context['url']} without the listing data")
    item["id"] = item["url"].split("/itm/")[1].split("?")[0]  # we can take ID from the URL
    item["price_original"] = css(".x-price-primary .ux-textspans::text")  # the price text sits in a nested span now
    item["price_converted"] = css(".x-price-approx__price ::text")  # ebay automatically converts price for some regions

    # " ::text" also reads the text after a <wbr> tag that ebay puts inside long words ("Pic<wbr>k")
    item["name"] = css_join("h1 span ::text")
    seller = sel.css('[data-testid=x-sellercard-atf] a[href*="/str/"]')
    item["seller_name"] = seller.css("span::text").get("").strip()
    seller_url = seller.css("::attr(href)").get("")
    item["seller_url"] = seller_url.split("?")[0] if seller_url else None
    # carousel images: pictures that are not shown yet carry a 1x1 placeholder in src and the full size
    # picture in data-zoom-src, and the carousel repeats its pictures, so each picture is kept once
    item["photos"] = []
    images = sel.css(".ux-image-filmstrip-carousel-item.image img") + sel.css(".ux-image-carousel-item.image img")
    for image in images:
        src = image.attrib.get("data-zoom-src") or image.attrib.get("data-src") or image.attrib.get("src")
        if src and not src.startswith("data:") and src not in item["photos"]:
            item["photos"].append(src)
    # description is an iframe (independant page). We can keep it as an URL or scrape it later.
    item["description_url"] = css("iframe#desc_ifr::attr(src)")
    # feature details from the description table:
    feature_table = sel.css("div.ux-layout-section--features")
    features = {}
    for dt in feature_table.css("dt.ux-labels-values__labels"):
        label = "".join(dt.css("::text").getall()).strip(":\n ")
        dd = dt.xpath("following-sibling::dd[1]")
        # a long value (the condition) is shown cut with a "Read more" button; its full text sits in a hidden block
        full_text = dd.css(".ux-expandable-textual-display-block-inline.hide > span > .ux-textspans::text").getall()
        value = "".join(full_text or dd.xpath(".//text()").getall()).strip(":\n ")
        if label:
            features[label] = value
    item["features"] = features
    return item


async def scrape_product(url: str) -> Dict:
    """Scrape ebay.com product listing page for product data"""
    page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    return parse_product(page)

async def scrape_product_variants(url: str) -> List[Dict]:
    """Scrape ebay.com product listing page for variant data (price, stock, quantity, images)"""
    page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    return parse_variants(page)

def parse_search(result: ScrapeApiResponse) -> List[Dict]:
    """Parse ebay.com search result page for product previews"""
    previews = []

    # only the result rows: carousels inside the results list hold their own <li> items
    for box in result.selector.css("ul.srp-results > li"):
        css = lambda css: box.css(css).get("").strip() or None
        location = box.xpath(".//*[contains(text(),'Located')]/text()").get()
        # some loads serve the newer "su-item-card" cards, with their own class names
        price = css(".s-card__price::text") or css(".s-item__price::text") or css(".su-item-card__price::text")
        url = css("a.s-card__link::attr(href)") or css("a.su-link::attr(href)")
        rating = box.xpath(".//span[contains(text(), 'positive')]/text()").get()
        subtitle_rows = box.css(".s-card__subtitle, .su-item-card__subtitle")

        if price is None:
            continue  # skip boxes inside the best selling container

        rating_count = None
        if rating:
            # "(1.2K)" or "(1M)"; round so "(32.3K)" gives 32300, not 32299
            count_match = re.search(r'\(([\d.]+)([KM]?)\)', rating)
            if count_match:
                count_str, suffix = count_match.groups()
                rating_count = round(float(count_str) * {"K": 1000, "M": 1000000}.get(suffix, 1))
        
        item = {
            "url": url.split("?")[0] if url else None,
            # a new listing's title starts with a "New Listing" label span
            "title": css(".s-card__title span:not(.s-card__new-listing)::text")
            or css(".su-item-card__title span::text"),
            "price": price,
            "shipping": box.xpath(".//*[contains(text(),'delivery')]/text()").get(),
            "location": location.split("Located in ")[1] if location else None,
            # the item condition ("Pre-Owned") is the last subtitle row, an earlier row can list the product's details
            "subtitles": (subtitle_rows[-1:].css("span::text").get() or "").strip() or None,
            "photo": css("img::attr(data-src)") or css("img::attr(src)"),
            "rating": re.search(r'[\d.]+%', rating).group() if rating and re.search(r'[\d.]+%', rating) else None,
            "rating_count": rating_count,
        }
        previews.append(item)
    return previews


def _get_url_parameter(url: str, param: str, default=None) -> Optional[str]:
    """get url parameter value"""
    query_params = dict(parse_qsl(urlparse(url).query))
    return query_params.get(param) or default


def _update_url_param(url: str, **params):
    """adds url parameters or replaces them with new values"""
    parsed_url = urlparse(url)
    query_params = dict(parse_qsl(parsed_url.query))
    query_params.update(params)
    updated_url = parsed_url._replace(query=urlencode(query_params))
    return urlunparse(updated_url)


async def scrape_search(url: str, max_pages: Optional[int] = None) -> List[Dict]:
    """Scrape Ebay's search for product preview data for given"""
    log.info("Scraping search for {}", url)

    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    results = parse_search(first_page)
    # find total amount of results for concurrent pagination
    total_results = first_page.selector.css(".srp-controls__count-heading>span::text").get()
    total_results = int(total_results.replace(",", "").replace(".", ""))
    items_per_page = int(_get_url_parameter(first_page.context["url"], "_ipg", default=60))
    total_pages = math.ceil(total_results / items_per_page)
    if max_pages and total_pages > max_pages:
        total_pages = max_pages
    other_pages = [
        ScrapeConfig(_update_url_param(first_page.context["url"], _pgn=i), **BASE_CONFIG)
        for i in range(2, total_pages + 1)
    ]
    log.info("Scraping search pagination of {} total pages for {}", len(other_pages), url)
    async for result in SCRAPFLY.concurrent_scrape(other_pages):
        if not isinstance(result, ScrapflyError):
            try:
                results.extend(parse_search(result))
            except Exception as e:
                log.error(f"failed to parse search: {result.context['url']}: {e}")
        else:
            log.error(f"failed to scrape {result.api_response.config['url']}, got: {result.message}")
    return results
