"""
This is an example web scraper for indeed.com used in scrapfly blog article:
https://scrapfly.io/blog/how-to-scrape-indeedcom/

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import json
import os
import re
from typing import Dict, List
import urllib

from loguru import logger as log
from scrapfly import ScrapeApiResponse, ScrapeConfig, ScrapflyClient, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    # Indeed.com requires Anti Scraping Protection bypass feature.
    "unblocker": True,
    "country": "US",
}


def parse_search_page(result):
    """Find hidden web data of search results in Indeed.com search page HTML"""
    regex_pattern = (
        r'window\.mosaic\.providerData\["mosaic-provider-jobcards"\]=((\[[^\}]+)?\{s*[^\}\{]{3,}?:.*\}([^\{]+\])?);'
    )
    match = re.findall(regex_pattern, result.content)
    if match:
        json_string = match[0][0]
        data = json.loads(json_string)
        return {
            "results": data["metaData"]["mosaicProviderJobCardsModel"]["results"],
            "meta": data["metaData"]["mosaicProviderJobCardsModel"]["tierSummaries"],
        }
    else:
        return {"results": [], "meta": []}


def _add_url_parameter(url, **kwargs):
    """Add or replace GET parameters in a URL"""
    url_parts = list(urllib.parse.urlparse(url))
    query = dict(urllib.parse.parse_qsl(url_parts[4]))
    query.update(kwargs)
    url_parts[4] = urllib.parse.urlencode(query)
    return urllib.parse.urlunparse(url_parts)


async def scrape_search(url: str, max_results: int = 1000) -> List[Dict]:
    """Scrape Indeed.com search for job listing previews"""
    log.info(f"scraping search: {url}")
    result_first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    data_first_page = parse_search_page(result_first_page)

    results = data_first_page["results"]
    total_results = sum(category["jobCount"] for category in data_first_page["meta"])
    # there's a page limit on indeed.com of 1000 results per search
    if total_results > max_results:
        total_results = max_results

    # pages of 10 start at 10, 20, ... below total_results (start=total_results would be past the end)
    other_pages = [
        ScrapeConfig(_add_url_parameter(url, start=offset), **BASE_CONFIG) for offset in range(10, total_results, 10)
    ]
    if not other_pages:
        return results
    log.info(f"scraping remaining {len(other_pages)} pages")

    async for result in SCRAPFLY.concurrent_scrape(other_pages):
        if not isinstance(result, ScrapflyError):
            data = parse_search_page(result)
            results.extend(data["results"])
        else:
            log.error(f"failed to scrape {result.api_response.config['url']}, got: {result.message}")
    return results


def parse_job_page(result: ScrapeApiResponse):
    """parse job data from job listing page"""
    match = re.search(r"window\._rootProps\s*=\s*", result.content)
    if not match:
        raise ValueError("could not find job data in page")
    root_props, _ = json.JSONDecoder().raw_decode(result.content, match.end())
    if not root_props.get("preloadedVJData"):
        # the page sometimes comes without its job data (seen in a nightly run), report it instead of a TypeError
        raise ValueError(
            f"indeed.com answered {result.context['url']} without the job data (page url: {root_props.get('url')})"
        )
    data = root_props["preloadedVJData"]["jobInfoWrapperModel"]["jobInfoModel"]
    job = {
        "description": data["sanitizedJobDescription"],
        **data["jobMetadataHeaderModel"],
        **(data["jobTagModel"] or {}),
        **data["jobInfoHeaderModel"],
    }
    # the header model leaves the salary empty: the pay the page shows is in its salaryInfoModel
    salary = root_props["preloadedVJData"].get("salaryInfoModel") or {}
    for key in ("salaryMin", "salaryMax", "salaryCurrency", "salaryType"):
        if job.get(key) is None and salary.get(key) is not None:
            job[key] = salary[key]
    return job


async def scrape_jobs(job_keys: List[str]):
    """scrape job page"""
    log.info(f"scraping {len(job_keys)} job listings")
    results = []
    urls = [f"https://www.indeed.com/viewjob?jk={job_key}" for job_key in job_keys]
    to_scrape = [ScrapeConfig(url, render_js=True, **BASE_CONFIG) for url in urls]
    async for result in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        results.append(parse_job_page(result))
    return results
