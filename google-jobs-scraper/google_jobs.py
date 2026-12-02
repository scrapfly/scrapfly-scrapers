"""
This is an example web scraper for google.com/search (Google Jobs vertical).

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

from datetime import datetime
import json
import os
from typing import List, Optional, TypedDict
import re
from urllib.parse import quote_plus
from scrapfly import ScrapeApiResponse, ScrapeConfig, ScrapflyClient

scrapfly_client = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    "unblocker": True,
    "proxy_pool": "public_residential_pool",
    "render_js": True,
}

# scrolls the results until the "No more jobs" marker shows. The loop always ends: it also stops after
# MAX_SCROLLS scrolls (about 1 scroll per second, the whole scrape has 150 seconds) and when MAX_IDLE
# scrolls in a row loaded no new job card (a full list needs about 20 loads of 10 jobs each)
SCROLL_JS = """
return (async () => {
    const MAX_SCROLLS = 90;
    const MAX_IDLE = 15;
    const isEnd = () => {
        const result = document.evaluate(
            '//*[contains(text(),"No more jobs")]',
            document,
            null,
            XPathResult.FIRST_ORDERED_NODE_TYPE,
            null
        );
        return !!result.singleNodeValue;
    };
    const countJobs = () => document.querySelectorAll(".EimVGf").length;
    let scrolls = 0, idle = 0, jobs = countJobs();
    while (!isEnd() && scrolls < MAX_SCROLLS && idle < MAX_IDLE) {
        window.scrollTo(0, document.body.scrollHeight);
        await new Promise(r => setTimeout(r, 1000));
        scrolls++;
        idle = countJobs() > jobs ? 0 : idle + 1;
        jobs = countJobs();
    }
    // why the scroll stopped, kept in the scrape result (browser_data.javascript_evaluation_result)
    return {end: isEnd(), scrolls: scrolls, jobs: jobs};
})()
"""


class JobResult(TypedDict):
    title: str
    company: Optional[str]
    location: Optional[str]
    posted_date: Optional[str]
    schedule_type: Optional[str]
    salary_range: Optional[str]
    description: Optional[str]
    qualifications: List[str]
    source_board: Optional[str]
    application_url: Optional[str]
    job_id: Optional[str]


class JobSearch(TypedDict):
    query: str
    location: str
    search_date: str
    jobs: List[JobResult]


def build_search_url(
    query: str,
    location: str,
    hl: str = "en",
    gl: str = "us",
    date_filter: Optional[str] = None,
) -> str:
    """Build a Google Jobs search URL using the udm=8 vertical tab."""
    # encode the search text so "&", "#" or "+" (e.g. "C++", "R&D") stay part of it; "," is kept as is
    q = quote_plus(f"{query} job near {location}", safe=",")
    url = f"https://www.google.com/search?q={q}&udm=8&hl={hl}&gl={gl}"
    if date_filter:
        url += f"&tbs={date_filter}"
    return url


def _parse_metadata(card) -> tuple[Optional[str], Optional[str], Optional[str]]:
    posted_date = salary_range = schedule_type = None
    for span in card.css("span.Yf9oye"):
        aria = span.attrib.get("aria-label", "")
        text = span.css("::text").get("").strip()
        if not text:
            continue
        if aria.startswith("Posted "):
            posted_date = text
        elif aria.startswith("Salary "):
            salary_range = text
        elif aria.startswith("Employment Type "):
            schedule_type = text
    return posted_date, salary_range, schedule_type


def _parse_location_and_source(loc_raw: str) -> tuple[Optional[str], Optional[str]]:
    """Split 'City, ST • via LinkedIn' into location and job board."""
    # the text keeps the page's spacing ("San Francisco, CA  (+1 other)      •  via ..."): one space between words
    loc_raw = " ".join(loc_raw.split())
    if " via " in loc_raw:
        location_part, source_part = loc_raw.split(" via ", 1)
        location = location_part.replace("•", "").strip() or None
        source = source_part.strip() or None
        return location, source
    return loc_raw.replace("•", "").strip() or None, None


def _extract_job_id(card) -> Optional[str]:
    share_url = card.attrib.get("data-share-url", "")
    match = re.search(r"htidocid=([^&]+)", share_url)
    return match.group(1) if match else None


def _first_posting_url(card) -> Optional[str]:
    """The job board link of the first apply option, from the card data ("jobs_posting_urls_1")."""
    data = card.xpath(".//@data-maindata").get("")
    match = re.search(r'"jobs_posting_urls_1","([^"]+)"', data)
    # the value is a JSON string ("\u003d" for "=")
    return json.loads(f'"{match.group(1)}"') if match else None


def _extract_application_url(card) -> Optional[str]:
    for anchor in card.css("a[href]"):
        label = " ".join(anchor.css("::text").getall())
        if "Apply" in label:
            href = anchor.attrib.get("href", "").strip()
            if href.startswith("/goto"):
                # the apply links are google redirects ("/goto?url=<token>"); the card data lists
                # the job board links in the same order
                return _first_posting_url(card) or href
            return href or None
    return None


def _extract_qualifications(card) -> List[str]:
    for heading in card.css("h4.XzFqK"):
        if "Qualifications" not in (heading.css("::text").get("") or ""):
            continue
        parent = heading.xpath("..")
        return [
            text
            for li in parent.css("li")
            if (text := li.css("::text").get("").strip())
        ]
    return []


def _extract_description(card) -> Optional[str]:
    visible = card.css("span.OOyDTc::text").getall()
    hidden = card.css("span.ejCXj::text").getall()
    # the hidden part continues the last visible line (often mid-word): join them without a separator,
    # unless the visible part ends with a line break
    ends_with_text = card.xpath("(.//span[contains(@class, 'OOyDTc')])[last()]/node()[last()][self::text()]")
    if visible and hidden and ends_with_text:
        visible[-1] += hidden.pop(0)
    text_parts = visible + hidden
    lines = [part.strip() for part in text_parts if part.strip()]
    return "\n".join(lines) if lines else None


def _parse_job_card(card) -> Optional[JobResult]:
    title = card.css(".tNxQIb.PUpOsf::text").get("").strip()
    if not title:
        return None

    location, source_board = _parse_location_and_source(
        card.css("div.wHYlTd.FqK3wc.MKCbgd::text").get("").strip()
    )
    posted_date, salary_range, schedule_type = _parse_metadata(card)

    return JobResult(
        title=title,
        company=card.css("div.wHYlTd.MKCbgd.a3jPc::text").get("").strip() or None,
        location=location,
        posted_date=posted_date,
        schedule_type=schedule_type,
        salary_range=salary_range,
        description=_extract_description(card),
        qualifications=_extract_qualifications(card),
        source_board=source_board,
        application_url=_extract_application_url(card),
        job_id=_extract_job_id(card),
    )


def parse_job_cards(response: ScrapeApiResponse) -> List[JobResult]:
    jobs: List[JobResult] = []
    for card in response.selector.css(".EimVGf"):
        # the scrolled list can show the same job card twice: keep the first one
        if (job := _parse_job_card(card)) and job not in jobs:
            jobs.append(job)
    return jobs


async def scrape_jobs(
    query: str,
    location: str,
    language: str = "en",
    country_code: str = "us",
    date_filter: Optional[str] = None,
) -> JobSearch:
    """Scrape Google Jobs for the given query and location."""
    url = build_search_url(query, location, language, country_code, date_filter)
    response = await scrapfly_client.async_scrape(
        ScrapeConfig(
            url,
            js=SCROLL_JS,
            rendering_wait=3000,
            retry=True,
            **BASE_CONFIG,
        )
    )    
    return JobSearch(
        query=query,
        location=location,
        search_date=datetime.now().strftime("%Y-%m-%d"),
        jobs=parse_job_cards(response),
    )
