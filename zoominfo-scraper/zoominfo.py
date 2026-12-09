"""
This is an example web scraper for zoominfo.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
from typing import Dict, List
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyAspError, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass zoominfo.com web scraping blocking
    "unblocker": True,
    # set the proxy country to CA
    "country": "CA",
}


def parse_company(response: ScrapeApiResponse) -> List[Dict]:
    """parse zoominfo company page for company data"""
    selector = response.selector
    data = selector.css("script#ng-state::text").get()
    data = json.loads(data)["pageData"]
    return data

def parse_directory(response: ScrapeApiResponse) -> dict:
    """parse zoominfo directory pages"""
    data = response.selector.css("script#ng-state::text").get()
    data = json.loads(data)    
    # Check which data source is available
    companies_search_data = data.get("companiesSearchData")
    ai_search_results = data.get("aiSearchResults")
    
    if companies_search_data:
        # Use companiesSearchData logic
        companies_data = companies_search_data.get("companies", [])
        companies = [company.get("companyUrl") for company in companies_data]
        pagination_data = companies_search_data.get("paginationData", {}).get("pages", [])
        pagination = [page.get("url") for page in pagination_data if page.get("url")]
    elif ai_search_results:
        # Use aiSearchResults logic
        companies_data = ai_search_results.get("data", [])
        companies = [company.get("companyUrl") for company in companies_data if company.get("companyUrl")]
        # For aiSearchResults, derive pagination from metadata
        total_results = ai_search_results.get("totalResults", 0)
        base_url = data.get("baseUrl", "")
        # Calculate pagination (assuming results per page based on current data length)
        results_per_page = len(companies_data) if companies_data else 10
        if results_per_page > 0 and total_results > 0:
            total_pages = (total_results + results_per_page - 1) // results_per_page
            # the page's own pagination control can end before that count (the site lists a limited number
            # of pages to visitors and answers 404 past its last one), so stop at the last page it shows
            shown_pages = [int(i) for i in response.selector.css("a.page-link::text").re(r"^\s*(\d+)\s*$")]
            if shown_pages:
                total_pages = min(total_pages, max(shown_pages))
            # this response is page 1, so the remaining pages start at 2
            pagination = [f"{base_url}?pageNum={i}" for i in range(2, total_pages + 1)]
        else:
            pagination = []
    else:
        # Neither data source available
        companies = []
        pagination = []
    
    return {"companies": companies, "pagination": pagination}

async def scrape_companies(urls: List[str]) -> List[Dict]:
    """scrape company data from zoominfo company pages"""
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    companies = []
    failed = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        # Check if this is a successful response or an error
        if isinstance(response, ScrapeApiResponse):
            try:
                companies.append(parse_company(response))
            except Exception as e:
                log.error(f"Failed to parse company data: {e}")
                failed.append(response.context["url"])
        else:
            # This is an error response (ApiHttpServerError, ScrapflyAspError, etc.)
            log.warning(f"Request failed with error: {response}")
            # Extract URL from the response context if available
            if hasattr(response, 'context') and 'url' in response.context:
                failed.append(response.context["url"])

    if len(failed) != 0:
        log.debug(f"{len(failed)} requests are blocked, trying again with render_js enabled and residential proxies")
        for url in failed:
            try:
                response = await SCRAPFLY.async_scrape(
                    ScrapeConfig(url, **BASE_CONFIG, render_js=True, proxy_pool="public_residential_pool")
                )
                companies.append(parse_company(response))
            except ScrapflyAspError:
                pass
    log.success(f"scraped {len(companies)} company pages data")
    return companies


# the earlier, misspelled name of scrape_companies, kept so that existing code keeps working
scrape_comapnies = scrape_companies


async def scrape_directory(url: str, scrape_pagination=True) -> List[str]:
    """scrape zoominfo directory pages for company page URLs"""
    # parse first page of the results
    response = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    data = parse_directory(response)
    companies = data["companies"]
    pagination = data["pagination"]
    # parse other pages of the results
    if scrape_pagination:
        for page_url in pagination:
            try:
                companies.extend(await scrape_directory("https://www.zoominfo.com" + page_url, scrape_pagination=False))
            except ScrapflyError as e:
                # a 404 means the listing ended before the computed page count: later pages cannot exist either
                if e.http_status_code == 404:
                    log.warning(f"directory page {page_url} not found, stopping pagination: {e.message}")
                    break
                # any other failure (block, quota, timeout, 5xx) is not hidden behind partial results
                raise
    log.success(f"scraped {len(companies)} company page URLs from directory pages")
    return companies


def parse_faqs(response: ScrapeApiResponse) -> List[Dict]:
    """parse faqs from Zoominfo company pages"""
    selector = response.selector
    faqs = []
    for faq in selector.xpath("//div[@class='faqs']/zi-directories-faqs-item"):
        question = faq.css("span.question::text").get()
        # the whole answer text: names, industries and competitors are links inside the answer
        # ("Tesla top competitors include: <a>Aptiv</a>, ..."), so the first text node alone stopped before them
        answer = "".join(faq.css("span.answer ::text").getall()).strip() or None
        # a long answer shows its first 350 characters and "... ", then the rest in a hidden span and a "Read More"
        # button: join the two parts without the dots and the button text (the site drops a space it cuts at)
        hidden = "".join(faq.css("span.answer span[style*='display:none'] ::text").getall()).rstrip()
        if answer and hidden:
            shown = answer[: answer.index(hidden)].strip().removesuffix("...")
            answer = shown + (" " if len(shown) == 349 else "") + hidden
        faqs.append({"question": question.strip() if question else None, "answer": answer})
    return faqs


async def scrape_faqs(url: str) -> List[Dict]:
    """scrape faqs from Zoominfo company pages"""
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(url=url, **BASE_CONFIG, render_js=True, auto_scroll=True, wait_for_selector="div.faqs")
    )
    faqs = parse_faqs(response)
    log.success(f"scraped {len(faqs)} FAQs from company page")
    return faqs
