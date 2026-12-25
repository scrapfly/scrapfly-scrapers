"""
This is an example web scraper for google.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import re
import html
import json
import operator
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote, urljoin, urlparse
from loguru import logger as log
from typing import Dict, List, TypedDict
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError


SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass Google web scraping blocking
    "unblocker": True,
    # set the poxy location to US
    "country": "US",
    "render_js": True,
}


class NoResults(Exception):
    "Raised when requesting pagination without results"
    pass


# Google no longer embeds destination URLs in the SERP HTML. Each organic result
# now links to an opaque redirect: /goto?url=<encrypted token>. The token can't be
# decoded locally, so the only way to get the real URL is to request the redirect.
GOTO_PREFIX = "/goto?url="


def parse_place(response: ScrapeApiResponse) -> Dict:
    """parse Google Maps place"""

    def aria_with_label(label):
        """gets aria element as is"""
        return selector.css(f"*[aria-label*='{label}']::attr(aria-label)")

    def aria_no_label(label):
        """gets aria element as text with label stripped off (None when the place has no such label, e.g. no phone)"""
        text = aria_with_label(label).get("")
        return text.split(label, 1)[1].strip() if label in text else None

    selector = response.selector
    result = {
        "name": "".join(selector.css("h1::text").getall()).strip(),
        "category": selector.xpath(
            "//button[contains(@jsaction, 'category')]/text()"
        ).get(),
        # most of the data can be extracted through accessibility labels:
        "address": aria_no_label("Address: "),
        "website": aria_no_label("Website: "),
        "phone": aria_no_label("Phone: "),
        "review_count": aria_with_label(" reviews").get(),
        # to extract star numbers from text we can use regex pattern for numbers: "\d+"
        "stars": aria_with_label(" stars").re(r"\d+.*\d+")[0],
        # star rows read "5 stars, 95,576 reviews": keep every digit of the count, without the thousands separators
        "5_stars": aria_with_label("5 stars").re(r"([\d,]+) review")[0].replace(",", ""),
        "4_stars": aria_with_label("4 stars").re(r"([\d,]+) review")[0].replace(",", ""),
        "3_stars": aria_with_label("3 stars").re(r"([\d,]+) review")[0].replace(",", ""),
        "2_stars": aria_with_label("2 stars").re(r"([\d,]+) review")[0].replace(",", ""),
        "1_stars": aria_with_label("1 stars").re(r"([\d,]+) review")[0].replace(",", ""),
    }
    return result


async def scrape_google_map_places(urls: List[str]) -> List[Dict]:
    """scrape google map place pages"""
    data = []
    js = [
        {"click": {"selector": "button[aria-label='Search']"}},
        {"wait_for_selector": {"selector": "//button[contains(@jsaction, 'reviewlegaldisclosure')]"}}
    ]  
    to_scrape = [
        ScrapeConfig(
            url=url,
            **BASE_CONFIG,
            js_scenario=js
        )
        for url in urls
    ]
    log.info(f"scraping {len(to_scrape)} google map place pages")
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        # a failed request comes back as an error object: log it and skip the page
        if isinstance(response, ScrapflyError):
            log.error(f"failed to scrape a google map place page: {response}")
            continue
        data.append(parse_place(response))
    return data


async def find_google_map_places(query: str) -> List[Dict]:
    script = """
        function waitCss(selector, n=1, require=false, timeout=5000) {
            console.log(selector, n, require, timeout);
            var start = Date.now();
            while (Date.now() - start < timeout){
                if (document.querySelectorAll(selector).length >= n){
                    return document.querySelectorAll(selector);
                }
            }
            if (require){
                throw new Error(`selector "${selector}" timed out in ${Date.now() - start} ms`);
            } else {
                return document.querySelectorAll(selector);
            }
        }

        var results = waitCss("div[aria-label*='Results for'] div a", 10, false);
        return Array.from(results).map((el) => el.getAttribute("href"));
    """
    log.info(f"scraping google map place pages for query: {query}")
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url=f"https://www.google.com/maps/search/{query.replace(' ', '+')}/?hl=en",
            render_js=True,
            js=script,
            wait_for_selector="//div[contains(@aria-label, 'Results for')]//div/a",
            country="US",
        )
    )
    urls = response.scrape_result["browser_data"]["javascript_evaluation_result"]
    # keep only place links and make relative ones absolute: the Scrapfly API rejects URLs without http(s)
    urls = [urljoin("https://www.google.com", url) for url in urls if url and "/maps/place/" in url]
    return urls


def parse_rich_snippets(response: ScrapeApiResponse):
    selector = response.selector
    snippet = selector.xpath(
        "//h2[re:test(.,'complementary results','i')]/following-sibling::div[1]"
    )
    data = {
        "title": snippet.xpath(".//*[@data-attrid='title']//text()").get(),
        "subtitle": snippet.xpath(".//*[@data-attrid='subtitle']//text()").get(),
        "website": snippet.xpath(
            ".//a[@data-attrid='visit_official_site']/@href"
        ).get(),
        "description": snippet.xpath(
            ".//div[@data-attrid='description']//span//text()"
        ).get(),
        "description_more_link": snippet.xpath(
            ".//div[@data-attrid='description']//@href"
        ).get(),
    }
    # get summary info rows
    data["info"] = {}
    for row in snippet.xpath(".//div[@data-md]/div/div/div[span]"):
        label = row.xpath(".//span/text()").get()
        value = row.xpath(".//a/text()").get()
        data["info"][label] = value
    # get social media links
    data["socials"] = {}
    for profile in snippet.xpath(
        ".//div[@data-attrid='kc:/common/topic:social media presence']//g-link/a"
    ):
        label = profile.xpath(".//text()").get()
        url = profile.xpath(".//@href").get()
        data["socials"][label] = url
    return data


def parse_keywords(response: ScrapeApiResponse) -> List[str]:
    """parse keywords from google search pages"""
    selector = response.selector
    related_search = []

    # the related searches are links to other searches; the pagination links ("2", "Next") carry start=
    xpath = (
        "//div[.//span[contains(text(), 'search for')]]/following-sibling::div"
        "//a[contains(@href, '/search') and not(contains(@href, 'start='))]"
    )
    for suggestion in selector.xpath(xpath):
        text = "".join(suggestion.xpath(".//text()").getall()).strip()
        if text:
            related_search.append(text)


    if not related_search:
        related_search = parse_related_suggestions(response)

    people_ask_for = [question.strip() for question in selector.css(".related-question-pair .CSkcDe::text").getall() if question.strip()]
    return {"related_search": related_search, "people_ask_for": people_ask_for}


def parse_related_suggestions(response: ScrapeApiResponse) -> List[str]:
    """parse the searches related to the query from the suggestions the page's search box loads for it.
    Some result pages have no "People also search for" block, but every page asks /complete/s for these
    (an empty q, pq the query just searched)"""
    related_search = []
    for xhr in response.scrape_result.get("browser_data", {}).get("xhr_call", []):
        url = xhr.get("url", "")
        # some background calls are recorded without a body (None)
        body = ((xhr.get("response") or {}).get("body") or "").strip()
        params = parse_qs(urlparse(url).query, keep_blank_values=True)
        if "/complete/s" not in url or params.get("q", [""])[0] or "pq" not in params or not body:
            continue
        try:
            # the answer starts with a line that keeps it from being run as a script: )]}'
            suggestions = json.loads(body.split("\n", 1)[1])[0]
        except (IndexError, TypeError, ValueError):
            continue
        for suggestion in suggestions:
            # zl 90000 marks a search related to the query; the others are trending searches
            if not isinstance(suggestion, list) or len(suggestion) < 4 or not isinstance(suggestion[3], dict):
                continue
            if suggestion[3].get("zl") != 90000:
                continue
            text = html.unescape(re.sub(r"<[^>]+>", "", str(suggestion[0]))).strip()
            if len(text.split()) > 2 and text not in related_search:
                related_search.append(text)
    return related_search


EXTRACTION_PROMPT = (
    "Extract a JSON object from this Google AI Mode search result page (udm=50). "
    "Ignore the top navigation, cookie banner, sign-in prompts, sidebar, "
    "related searches, and the follow-up input at the bottom.\n"
    "Fields:\n"
    "- query: the original search query shown above the AI answer\n"
    "- answer: the AI Mode answer text from the main answer column only. "
    "Return plain text with paragraph breaks. Do not include markdown links, "
    "bullet markdown syntax, tables, or inline citation URLs.\n"
    "- sources: array of source cards from the dedicated sources panel attached "
    "to the AI answer (small cards with a title, external link, and snippet). "
    "Include only those panel cards, not inline links mentioned inside the answer "
    "body and not sidebar or related-result links. Each item has:\n"
    "  - title: source page title\n"
    "  - url: full destination URL\n"
    "  - snippet: short excerpt on the card, or null if missing\n"
    "Return only the JSON object."
)


class AiModeSource(TypedDict):
    title: str
    url: str
    snippet: str | None


class AiModeResult(TypedDict):
    query: str
    answer: str
    sources: List[AiModeSource]
    captured_at: str


async def scrape_keywords(query: str) -> List[str]:
    """request google search page for keyword data"""
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            f"https://www.google.com/search?hl=en&q={quote(query)}", **BASE_CONFIG
        )
    )
    data = parse_keywords(response)
    log.success(
        f"scraped {len(data['related_search'])} related search kws and {len(data['people_ask_for'])} FAQs"
    )
    return data


def parse_serp(response: ScrapeApiResponse) -> List[Dict]:
    """parse search results from google search page"""
    results = []
    selector = response.selector
    has_data = selector.xpath("//h1[contains(text(),'Search Results')]").get()
    if not has_data:
        raise NoResults("No search results found")

    if "start" not in response.context["url"]:
        position = 0
    else:
        position = int(response.context["url"].split("start=")[-1])

    for box in selector.xpath(
        "//div[@id='search']/div/div/div"
    ):
        title = box.xpath(".//h3/text()").get()
        url = box.xpath(".//h3/../@href").get()
        description = "".join(box.xpath(".//div[@data-sncf]//text()").getall())
        if not title or not url:
            continue

        if url.startswith("/"):
            url = "https://www.google.com" + url
        position += 1
        results.append(
            {
                "position": position,
                "title": title,
                "url": url,
                "origin": box.xpath(".//div[*[cite]]/div/span/text()").get(),
                "domain": parse_domain(url),
                "description": description.split(" — ")[-1] if description else None,
                "date": parse_date(box),
            }
        )
    results.sort(key=lambda x: x["position"])
    return results


def parse_domain(url: str) -> str:
    """get the bare domain of a URL"""
    return urlparse(url).netloc.replace("www.", "")


# either an absolute date ("Sep 10, 2026") or a relative one ("2 years ago")
DATE_PATTERN = re.compile(
    r"[A-Z][a-z]{2,8} \d{1,2}, \d{4}"
    r"|\d+ (?:second|minute|hour|day|week|month|year)s? ago"
)


def parse_date(box) -> str:
    """parse the publication date of a search result, if it shows one"""
    # most results put the date in front of the snippet: "Sep 10, 2026 — ..."
    date = box.xpath(".//span[contains(text(),' —')]/span/text()").get()
    if date:
        return date
    # video results show it next to the view count: "3.2K+ views · 2 years ago"
    meta = "".join(box.xpath(".//div[*[cite]]//text()").getall())
    match = DATE_PATTERN.search(meta)
    return match.group(0) if match else None


def parse_published(response: ScrapeApiResponse):
    """the publication date the destination page declares in its JSON-LD, if any"""
    for script in response.selector.xpath("//script[@type='application/ld+json']/text()").getall():
        match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', script)
        if match:
            return match.group(1)
    return None


async def resolve_goto_redirects(results: List[Dict]) -> List[Dict]:
    """resolve Google's /goto?url= redirects into the real destination URLs"""

    # dedupe: the same redirect can show up on more than one page
    resolved = {result["url"]: None for result in results if GOTO_PREFIX in result["url"]}
    published = {}
    if not resolved:
        return results

    config = {**BASE_CONFIG, "render_js": False}
    to_scrape = [
        # a blocked or dead destination mustn't abort the batch, and it's not worth
        # retrying - the redirect Google returned is all we're after here
        ScrapeConfig(url, **config, raise_on_upstream_error=False, retry=False)
        for url in resolved
    ]
    log.info(f"resolving {len(to_scrape)} google /goto redirect URLs")
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, Exception):
            # the redirect is already followed by the time the destination errors,
            # so the failed response still tells us where it pointed to
            error, response = response, getattr(response, "api_response", None)
            if response is None:
                log.warning(f"failed to resolve a goto URL: {error}")
                continue
        requested = response.result["config"]["url"]
        destination = response.scrape_result["url"]
        if GOTO_PREFIX in destination:  # no redirect happened
            log.warning(f"goto URL did not redirect: {requested}")
            continue
        resolved[requested] = destination
        published[requested] = parse_published(response)

    for result in results:
        goto = result["url"]
        destination = resolved.get(goto)
        if destination:
            result["url"] = destination
            result["domain"] = parse_domain(destination)
            result["date"] = result["date"] or published.get(goto)
    log.success(f"resolved {sum(1 for url in resolved.values() if url)}/{len(resolved)} goto URLs")
    return results


async def scrape_serp(query: str, max_pages: int = None, resolve_goto_urls: bool = True) -> List[Dict]:
    """query google search for serp results"""
    results = []
    results_per_page = 10
    offset = (max_pages or 1) * results_per_page  # 10 results per page; no page count given: the first page only
    to_scrape = [
        ScrapeConfig(
            f"https://www.google.com/search?hl=en&q={quote(query)}&start={cursor}",
            **BASE_CONFIG,
        )
        for cursor in range(0, offset, 10)
    ]

    log.info(f"scraping {len(to_scrape)} search pages for the query: {query}")
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        try:
            data = parse_serp(response)
            results.extend(data)
        except NoResults:  # catch any exception
            log.warning("Encouterned search page without results")
            continue
        except Exception as e:
            log.error(f"Error occured: {e}")
            continue
    log.success(f"scraped {len(results)} SERP results of the query: {query}")
    if resolve_goto_urls:
        results = await resolve_goto_redirects(results)
    results.sort(key=operator.itemgetter("position"))
    return results

async def scrape_ai_mode(query: str, hl: str = "en", gl: str = "US") -> AiModeResult:
    """scrape Google AI Mode (udm=50) search results"""
    url = f"https://www.google.com/search?q={quote(query)}&udm=50&hl={hl}&gl={gl}"
    log.info(f"scraping Google AI Mode for query: {query!r}")
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url,
            **BASE_CONFIG,
            extraction_prompt=EXTRACTION_PROMPT,
            wait_for_selector='button[aria-label="Good response"][aria-pressed="false"]',
            rendering_wait=5000,
        )
    )
    scrape_result = response.scrape_result or {}
    extracted = scrape_result.get("extracted_data") or {}
    data = extracted.get("data")
    data["captured_at"] = datetime.now(timezone.utc).isoformat()
    log.success(f"scraped AI Mode answer ({len(data.get('sources', []))} sources)")
    return data
