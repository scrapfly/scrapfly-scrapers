"""
This is an example web scraper for immobilienscout24.de.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import os
import re
import json
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError
from typing import Dict, List
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from pathlib import Path
from loguru import logger as log

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass web scraping blocking
    "unblocker": True,
    # set the proxy country to Germany
    "country": "de"
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


def find_json_objects(text: str, decoder=json.JSONDecoder()):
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


def page_object(html: str, key: str) -> Dict:
    """the JSON object written right after key in the page's scripts ({} when missing)"""
    start = html.find(key)
    if start == -1:
        return {}
    brace = html.find("{", start + len(key))
    if brace == -1 or html[start + len(key) : brace].strip():
        return {}
    try:
        return json.JSONDecoder().raw_decode(html, brace)[0]
    except ValueError:
        log.warning(f"could not read the page data after {key}")
        return {}


def strip_text(text):
    """remove extra spaces while handling None values"""
    if text != None:
        text = text.strip()
    return text


def rooms_number(text: str):
    """room count as an int ("3"), or a float for half rooms ("2,5" -> 2.5), which int() could not read"""
    if text is None:
        return None
    number = float(text.replace(",", "."))
    return int(number) if number.is_integer() else number


def parse_property_page(response: ScrapeApiResponse):
    """parse property listing data from property pages"""
    selector = response.selector
    property_link = selector.xpath("//link[@rel='canonical']").attrib["href"]
    title_xpath = "//h1[@id='expose-title' or @data-qa='expose-title']/text()"
    title = strip_text(selector.xpath(title_xpath).get())
    description = selector.xpath("//meta[@name='description']").attrib["content"]
    address = selector.xpath("//div[@class='address-block']/div/span[2]/text()").get()
    if not address:  # the address block of the current page layout
        texts = selector.xpath("//div[@data-qa='is24-expose-address']//text()").getall()
        address = " ".join(" ".join(texts).split()) or None
    floors_number = strip_text(selector.xpath("//dd[contains(@class, 'etage')]/text()").get())
    living_space = strip_text(selector.xpath("//dd[contains(@class, 'wohnflaeche')]/text()").get())
    vacant_from = strip_text(selector.xpath("//dd[contains(@class, 'bezugsfrei')]/text()").get())
    number_of_rooms = strip_text(selector.xpath("//dd[contains(@class, 'zimmer')]/text()").get())
    garage = strip_text(selector.xpath("//dd[contains(@class, 'garage-stellplatz')]/text()").get())
    additional_sepcs = []
    for spec in selector.xpath("//div[contains(@class, 'criteriagroup boolean-listing')]//span[contains(@class, 'palm-hide')]"):
        additional_sepcs.append(spec.xpath("./text()").get())
    if not additional_sepcs:  # the current page layout shows the specs as tags (data-qa "is24qa-<spec>-label")
        for spec in selector.css("span[data-qa^='is24qa-'][data-qa$='-label']"):
            additional_sepcs.append(" ".join(spec.css("::text").getall()).strip())
    price_without_heating = strip_text(selector.xpath("//dd[contains(@class, 'kaltmiete')]/text()").get())
    price_per_meter = strip_text(selector.xpath("//dd[contains(@class, 'preism')]/text()").get())
    basic_rent = strip_text(selector.xpath("//div[contains(@class, 'kaltmiete')]/span/text()").get())
    if not basic_rent:  # the base rent box of the current page header
        rent_box = "//div[contains(@class, 'maincriteria-baserent')]/span[@class='is24-preis-value']/text()"
        basic_rent = strip_text(selector.xpath(rent_box).get())
    if not basic_rent:  # the base rent box since 2026-11-30 (is24qa-maincriteria-baserent-label-main)
        rent_box = "//div[contains(concat(' ', @class, ' '), ' is24qa-maincriteria-baserent-label-main ')]/span/text()"
        basic_rent = strip_text(selector.xpath(rent_box).get())
    additional_costs = strip_text(selector.xpath("//dd[contains(@class, 'nebenkosten')]/text()").extract()[1].replace("\n", ""))
    heating_costs = strip_text(selector.xpath("//dd[contains(@class, 'heizkosten')]/text()").extract()[1].replace("\n", ""))
    total_rent = strip_text(selector.xpath("//dd[contains(@class, 'gesamtmiete')]/text()").get())
    deposit = strip_text(selector.xpath("//dd[contains(@class, 'ex-spacelink')]/div/text()").get())
    garage_parking_rent = selector.xpath("//dd[contains(@class, 'garagestellplatz')]/text()").get()
    if garage_parking_rent:
        garage_parking_rent = strip_text(garage_parking_rent)
    construction_year = strip_text(selector.xpath("//dd[contains(@class, 'baujahr')]/text()").get())
    energy_sources = strip_text(selector.xpath("//dd[contains(@class, 'wesentliche-energietraeger')]/text()").get())
    energy_certificate = strip_text(selector.xpath("//dd[@class='is24qa-energieausweis grid-item three-fifths']/text()").get())
    # the type ("Bedarfsausweis") has its own row; 'energieausweis' alone first matches the certificate row ("liegt vor")
    energy_certificate_type = strip_text(selector.xpath("//dd[contains(@class, 'energieausweistyp')]/text()").get())
    energy_certificate_date = strip_text(selector.xpath("//dd[contains(@class, 'baujahr-laut-energieausweis')]/text()").get())
    final_energy_requirement = strip_text(selector.xpath("//dd[contains(@class, 'endenergiebedarf')]/text()").get())
    property_images = []
    for image in selector.xpath("//div[@class='sp-slides']//div[contains(@class, 'sp-slide')]"):
        try:
            if image.xpath("./img").attrib["data-src"]:
                property_images.append(image.xpath("./img").attrib["data-src"].split("/ORIG")[0])
        except:
            pass
    # the gallery slides are gone: the page data lists the images ("galleryData": {"images": [...]})
    # and says whether there is a video ("galleryEntry": {"hasVideo": ...})
    if not property_images:
        for image in page_object(response.content, "galleryData:").get("images") or []:
            if image.get("fullSizePictureUrl"):
                property_images.append(image["fullSizePictureUrl"].split("/ORIG")[0])
    video_available = bool(selector.xpath("//button[contains(@class, 'gallery-video')]/text()").get())
    video_available = video_available or '"galleryEntry":{"hasVideo":true' in response.content
    internet_speed = selector.xpath("//a[contains(@class, 'mediaavailcheck')]/text()").get()
    internet_available = bool(internet_speed)
    # the "mediaavailcheck" link is the "Verfügbarkeit prüfen" (check availability) link, shown when internet is
    # not confirmed; the page data says whether it is available ("obj_telekomInternetAvailable":"true")
    telekom_internet = re.search(r'"obj_telekomInternetAvailable":"(\w+)"', response.content)
    if telekom_internet:
        internet_available = telekom_internet.group(1) == "true"
    agency_name = selector.xpath("//span[@data-qa='companyName']/text()").get()
    agency_address = ""
    for text in selector.xpath("//ul[li[span[@data-qa='companyName']]]/li[position() >= 3 and position() <= 4]/text()").getall():
        agency_address = agency_address + text
    if not agency_name:
        # the old contact box is gone: the agency name and address are in the page data
        agency_name = page_object(response.content, '"realtorInformation":').get("companyName")
        company_address = page_object(response.content, '"companyAddress":')
        if any(company_address.values()):
            # same format as the old box, whose street and postcode lines were joined without a space
            street = f"{company_address.get('street', '')} {company_address.get('streetNumber', '')}".strip()
            agency_address = f"{street}{company_address.get('postcode', '')} {company_address.get('city', '')}".strip()

    # return the data into a JSON object
    data = {
        "id": int(property_link.split("/")[-1]),
        "title": title,
        "description": description,
        "address": address,
        "propertyLlink": property_link,
        "propertySepcs": {
            "floorsNumber": floors_number,
            "livingSpace": living_space,
            "livingSpaceUnit": "Square Meter",
            "vacantFrom": vacant_from,
            "numberOfRooms": rooms_number(number_of_rooms),
            "Garage/parking space": garage,
            "additionalSpecs": additional_sepcs,
            "internetAvailable": internet_available,
        },
        "price": {
                "priceWithoutHeadting": price_without_heating,
                "priceperMeter": price_per_meter,
                "additionalCosts": additional_costs,
                "heatingCosts": heating_costs,
                "totalRent": total_rent,
                "basisRent": basic_rent,
                "deposit": deposit,
                "garage/parkingRent": garage_parking_rent,
                "priceCurrency": price_without_heating.split(" ")[1],    
        },
        "building": {
            "constructionYear": int(construction_year) if construction_year is not None else None,
            "energySources": energy_sources,
            "energyCertificate": energy_certificate,
            "energyCertificateType": energy_certificate_type,
            "energyCertificateDate": int(energy_certificate_date) if energy_certificate_date is not None else None, 
            "finalEnergyRrequirement": final_energy_requirement,
        },
        "attachments": {
            "propertyImages": property_images,
            "videoAvailable": video_available,
        },
        "agencyName": agency_name,
        "agencyAddress": agency_address,
    }
    return data


def parse_search(response: ScrapeApiResponse) -> List[Dict]:
    """parse script tags for json search results """
    selector = response.selector
    script = selector.xpath("//script[contains(text(),'searchResponseModel')]/text()").get()
    # the site sometimes answers with an incomplete page: no search data script, or a script cut off mid-way
    search_model = next((i for i in find_json_objects(script or "") if "searchResponseModel" in i), None)
    if search_model is None:
        title = selector.xpath("//title/text()").get()
        url = response.context["url"]
        raise ValueError(f"immobilienscout24.de returned a search page without its search data: {url} ({title})")
    json_data = search_model["searchResponseModel"]["resultlist.resultlist"]
    search_data = json_data["resultlistEntries"][0]["resultlistEntry"]
    # since 2026-12-01 the entries no longer carry "@id" (nor the "@creation"/"@modification"/"@publishDate" dates):
    # rebuild "@id" from "realEstateId", in its old first place
    search_data = [entry if "@id" in entry else {"@id": str(entry["realEstateId"]), **entry} for entry in search_data]
    max_pages = json_data["paging"]["numberOfPages"]
    return {"search_data": search_data, "max_pages": max_pages}


def page_url(url: str, name: str, page: int) -> str:
    """the search URL with its page query parameter set, the URL's other parameters kept"""
    parts = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != name]
    return urlunparse(parts._replace(query=urlencode(query + [(name, page)])))


async def scrape_search(url: str, scrape_all_pages: bool, max_scrape_pages: int = 10) -> List[Dict]:
    """scrape immobilienscout24 search pages"""
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    data = parse_search(first_page)
    search_data = data["search_data"]
    max_search_pages = data["max_pages"]

    if scrape_all_pages == False and max_scrape_pages < max_search_pages:
        max_scrape_pages = max_scrape_pages
    # scrape all available pages in the search if scrape_all_pages = True or max_pages > total_search_pages
    else:
        max_scrape_pages = max_search_pages
    print(f"scraping search {url} pagination ({max_scrape_pages - 1} more pages)")

    # scrape the remaining search pages concurrently
    to_scrape = [
        ScrapeConfig(page_url(url, "pagenumber", page), **BASE_CONFIG)
        for page in range(2, max_scrape_pages + 1)
    ]
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        search_data.extend(parse_search(response)["search_data"])

    print(f"scraped {len(search_data)} proprties from {url}")
    return search_data


async def scrape_properties(urls: List[str]) -> List[Dict]:
    """scrape listing data from immoscout24 proeprty pages"""
    # add the property pages in a scraping list
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    properties = []
    # scrape all property pages concurrently
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        try:
            data = parse_property_page(response)
            properties.append(data)
        except:
            log.error("an issue occurred while parsing property page, is the listing expired?")
            pass
    log.info(f"scraped {len(properties)} property listings")
    return properties