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


class JobKeyMismatch(ValueError):
    """the page opened another job than the requested key (a stale key)"""


def parse_job_page(result: ScrapeApiResponse):
    """parse job data from job listing page"""
    match = re.search(r"window\._rootProps\s*=\s*", result.content)
    if match:
        root_props, _ = json.JSONDecoder().raw_decode(result.content, match.end())
    else:
        # job page opened in the search page's two-pane view (/jobs?...&vjk=<key>): same job data in _initialData
        match = re.search(r"window\._initialData\s*=\s*", result.content)
        if not match:
            raise ValueError("could not find job data in page")
        initial_data, _ = json.JSONDecoder().raw_decode(result.content, match.end())
        root_props = {
            "url": initial_data.get("requestPath"),
            "preloadedVJData": (initial_data.get("autoOpenTwoPaneViewjobResponse") or {}).get("body"),
        }
        # the search page auto-opens a job of its own choosing (e.g. its first result) when the vjk key is stale:
        # never return another job under the requested key
        requested = urllib.parse.parse_qs(urllib.parse.urlparse(result.context["url"]).query).get("vjk", [None])[0]
        body = root_props["preloadedVJData"] or {}
        opened = (
            ((body.get("jobInfoWrapperModel") or {}).get("jobInfoModel") or {}).get("structuredDataJobSummaryModel")
            or {}
        ).get("jobKey")
        if body and requested and opened != requested:
            raise JobKeyMismatch(f"indeed.com opened job {opened} instead of {requested}")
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
    # /viewjob?jk= now redirects scrapers to indeed's login page (bot detection); the search page opens the
    # job given in its vjk parameter in its two-pane view and embeds the same job data
    urls = [f"https://www.indeed.com/jobs?q=jobs&vjk={job_key}" for job_key in job_keys]
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    async for result in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        try:
            results.append(parse_job_page(result))
        except JobKeyMismatch as e:  # a stale key: skip that job like a failed request, keep the others
            log.error(f"skipping {result.context['url']}: {e}")
    return results
