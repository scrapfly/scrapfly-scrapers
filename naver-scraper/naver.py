"""
This is an example web scraper for Naver.com used in scrapfly blog article:
https://scrapfly.io/blog/how-to-scrape-naver/

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
import re
from html import unescape
from pathlib import Path
from urllib.parse import urlencode
from loguru import logger as log
from typing import List, Dict, TypedDict, Optional, Literal, Any

from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # Naver.com requires Anti Scraping Protection bypass feature.
    # for more: https://scrapfly.io/docs/scrape-api/anti-scraping-protection
    "unblocker": True,
    "render_js": True,
    "country": "kr", # match the domain's country
    "proxy_pool": "public_residential_pool",
}

output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)

SearchType = Literal["web", "image", "blog", "cafe", "kin", "news", "influencer", "short content", "video"]
SortType = Literal["sim", "date", "asc", "dsc"]
PeriodType = Literal["all", "1d", "1w", "1m", "6m", "1y"]


def _build_nso_filter(sort: Optional[SortType] = None, period: Optional[PeriodType] = None) -> str:
    """
    Build NSO (Naver Search Options) filter string.

    NSO format: so:{sort},p:{period}
    - so: sort order (dd=date desc, da=date asc, r=relevance)
    - p: period filter (1d, 1w, 1m, 6m, 1y)
    Args:
        sort: Sort type (sim, date, asc, dsc)
        period: Time period filter (all, 1d, 1w, 1m, 6m, 1y)
    Returns:
        NSO filter string
    """
    nso_parts = []
    if sort:
        sort_map = {
            "sim": "r",  # relevance
            "date": "dd",  # date descending (recent first)
            "asc": "da",  # date ascending (oldest first)
            "dsc": "dd",  # date descending (alias)
        }
        nso_parts.append(f"so:{sort_map.get(sort, 'r')}")
    if period:
        nso_parts.append(f"p:{period}")

    return ",".join(nso_parts) if nso_parts else ""


def _build_search_url(
    query: str,
    search_type: SearchType = "web",
    page: int = 1,
    display: int = 10,
    sort: Optional[SortType] = None,
    period: Optional[PeriodType] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> str:
    """
    Build comprehensive Naver search URL with all parameters.

    Args:
        query: Search term (supports Korean UTF-8)
        search_type: Type of search (web, image, blog, cafe, kin, etc.)
        page: Page number (1-indexed)
        display: Results per page (default 10)
        sort: Sort type (sim, date, asc, dsc)
        period: Time period filter (all, 1d, 1w, 1m, 6m, 1y)

    Returns:
        Complete Naver search URL
    """
    base_url = "https://search.naver.com/search.naver"

    # calculate pagination start parameter: (page - 1) * display + 1
    start = (page - 1) * display + 1

    params = {
        "query": query,
        "start": start,
    }

    type_configs = {
        # the web documents are listed with the other integrated results; where=web returns the same page
        # for every start value, so the pages are read from the integrated results list instead
        "web": {
            "ssc": "tab.ur.all",
        },
        "image": {
            "where": "image",
            "ssc": "tab.image.all",
        },
        "blog": {
            "where": "blog",
            "ssc": "tab.blog.all",
        },
        "cafe": {
            "where": "cafe",
            "ssc": "tab.cafe.all",
        },
        "kin": {
            "where": "kin",
            "ssc": "tab.kin.kqna",
        },
        "news": {
            "where": "news",
            "ssc": "tab.news.all",
        },
        "influencer": {
            "where": "influencer",
            "ssc": "tab.influencer.all",
        },
        "short content": {
            "ssc": "tab.shortents.all",
        },
        "video": {
            "where": "video",
            "ssc": "tab.video.all",
        },
    }

    params.update(type_configs.get(search_type, {"where": search_type}))

    nso = _build_nso_filter(sort, period)
    if nso:
        params["nso"] = nso

    query_string = urlencode(params)
    return f"{base_url}?{query_string}"


class SearchWebResult(TypedDict):
    title: str
    url: str
    snippet: str
    source: str
    rank: int


class SearchImageResult(TypedDict):
    title: str
    link: str
    source: str
    image_url: str
    thumbnail_url: str
    img_id: str
    color: str
    date: str
    writer: str
    domain: str
    rank: int


class BlogPost(TypedDict):
    url: str
    title: str
    content: str
    author: Optional[str]
    date: Optional[str]
    thumbnail: Optional[str]
    category: Optional[str]


class NewsArticle(TypedDict):
    url: str
    title: str
    description: Optional[str]
    content: str
    press: Optional[str]
    date: Optional[str]
    modified_date: Optional[str]
    images: List[str]
    sections: List[str]
    origin_url: Optional[str]


def _extract_json_from_html(content: str, start_pos: int) -> Optional[str]:
    """Extract a balanced JSON object from HTML at start_pos (opening brace); returns JSON or None."""
    brace_count = 0
    in_string = False
    escape = False

    for i in range(start_pos, len(content)):
        char = content[i]

        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue

        if not in_string:
            if char == "{":
                brace_count += 1
            elif char == "}":
                brace_count -= 1
                if brace_count == 0:
                    return content[start_pos : i + 1]

    return None


def _js_to_json(js_str: str) -> str:
    """Convert JavaScript object notation to valid JSON."""

    def replacer(m: re.Match) -> str:
        s = m.group(0)
        if s[0] == '"':
            return s
        if s[0] == "'":
            inner = s[1:-1].replace("\\'", "'").replace('"', '\\"')
            return f'"{inner}"'
        return f'{m.group(1)}"{m.group(2)}":'

    js_str = re.sub(
        r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|([{,\s])([a-zA-Z_$][a-zA-Z0-9_$]*)\s*:',
        replacer,
        js_str,
    )
    return re.sub(r",(\s*[}\]])", r"\1", js_str)


def parse_web_search(result: ScrapeApiResponse) -> dict[str, Any]:
    """
    Parse web search results from JSON embedded in HTML.

    Args:
        result: ScrapFly API response

    Returns:
        Dictionary containing results and max_pages
    """
    content = result.content
    selector = result.selector
    results: List[SearchWebResult] = []

    # the page is built from many `<name>.bootstrap(document.getElementById("fdr-..."), {...})` calls
    # (the object was named `entry`, now `r`),
    # one per content block; the web documents are the blocks whose container is tagged data-meta-ssuid="web"
    web_block_ids = set(selector.css('[data-meta-ssuid="web"]::attr(id)').getall())
    pattern = r'\w+\.bootstrap\(document\.getElementById\("([^"]+)"\),\s*\{'
    for match in re.finditer(pattern, content):
        if match.group(1) not in web_block_ids:
            continue
        json_start = content.index("{", match.end() - 1)
        json_str = _extract_json_from_html(content, json_start)
        if not json_str:
            continue
        try:
            data = json.loads(json_str)
            items = data.get("data", {}).get("state", {}).get("items", [])
            for item in items:
                props = item if isinstance(item, dict) else {}
                # the title is HTML: drop the <mark> highlights and decode "&lt;", "&amp;"... like the page shows it
                title = unescape(props.get("title", "").replace("<mark>", "").replace("</mark>", ""))
                url = props.get("href", "")

                if not title or not url:
                    continue

                source = None
                subtexts = props.get("profile", {}).get("subTexts", [])
                if subtexts:
                    source = subtexts[0].get("text", "") if isinstance(subtexts[0], dict) else str(subtexts[0])

                click_log = props.get("clickLog", {})
                rank = click_log.get("title", {}).get("r") or click_log.get("profile", {}).get("r") or len(results) + 1

                snippet = props.get("bodyText", "")
                if not snippet:
                    # some results show a bullet list under the title instead of a body text
                    snippet = " ".join(line.get("text", "") for line in (props.get("list") or {}).get("contents", []))

                results.append(
                    {
                        "title": title,
                        "url": url,
                        "snippet": snippet.replace("<mark>", "").replace("</mark>", ""),
                        "source": source,
                        "rank": rank,
                    }
                )
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            log.debug(f"JSON parsing error: {e}")

    max_pages = 1
    page_numbers = []
    for link in selector.css("div.sc_page_inner a.btn"):
        href = link.css("::attr(href)").get("")
        text = link.css("::text").get("")

        page_match = re.search(r"[?&]page=(\d+)", href)
        if page_match:
            page_numbers.append(int(page_match.group(1)))
        elif text and text.strip().isdigit():
            page_numbers.append(int(text.strip()))

    if page_numbers:
        max_pages = max(page_numbers)
    num_of_displayed_results = len(results)

    return {
        "results": results,
        "max_pages": max_pages,
        "num_of_displayed_results": num_of_displayed_results,
    }


def _parse_image_items(items: List[Dict]) -> List[SearchImageResult]:
    """Turn the image items of the page data or of the image list API into results."""
    results: List[SearchImageResult] = []
    for idx, item in enumerate(items, 1):
        if item.get("type") != "image":
            continue

        # "originalUrl" is the picture itself and "viewerThumb" its resized copy on Naver's image server
        # (the items have no "thumbnail" key, so both fields used to hold the resized copy)
        viewer_thumb = item.get("viewerThumb", "")
        thumbnail = item.get("thumbnail", viewer_thumb)

        title = (
            item.get("title", "")
            .replace("<mark>", "")
            .replace("</mark>", "")
        )

        results.append(
            {
                "title": title,
                "link": item.get("link", ""),
                "source": item.get("source", ""),
                "image_url": item.get("originalUrl") or viewer_thumb,
                "thumbnail_url": thumbnail,
                "img_id": item.get("imgId", ""),
                "color": item.get("color", ""),
                "date": item.get("dateInfo", ""),
                "writer": item.get("writerTitle", ""),
                "domain": item.get("tld", ""),
                "rank": idx,
            }
        )
    return results


# the image tab shows 50 items, then loads the next ones from this API while scrolling;
# the search page itself ignores "start" and returns the first 50 items again
IMAGE_API_URL = "https://s.search.naver.com/p/c/image/46/search.naver"
IMAGE_PAGE_SIZE = 50


def _find_image_api_url(result: ScrapeApiResponse) -> str:
    """The image API address (with its version number) as the search page lists it."""
    match = re.search(r"https://s\.search\.naver\.com/p/c/image/\d+/search\.naver", result.content)
    return match.group(0) if match else IMAGE_API_URL


def _build_image_api_url(
    query: str,
    page: int,
    sort: Optional[SortType] = None,
    period: Optional[PeriodType] = None,
    api_url: str = IMAGE_API_URL,
) -> str:
    """Build the image list API URL of a results page (page 2 = items 51-100)."""
    params = {
        "where": "image",
        "section": "image",
        "ssc": "tab.image.all",
        "api_type": "pc_tab_more",
        "query": query,
        "start": (page - 1) * IMAGE_PAGE_SIZE + 1,
        "display": IMAGE_PAGE_SIZE,
    }
    nso = _build_nso_filter(sort, period)
    if nso:
        params["nso"] = nso
    return f"{api_url}?{urlencode(params)}"


def parse_image_api(result: ScrapeApiResponse) -> Dict[str, Any]:
    """Parse a page of the image list API (JSON with the same items as the page data)."""
    items = json.loads(result.content).get("items", [])
    results = _parse_image_items(items)
    return {
        "results": results,
        # -1 = no more results, like parse_image_search
        "num_of_displayed_results": len(results) if items else -1,
    }


def parse_image_search(result: ScrapeApiResponse) -> Dict[str, Any]:
    """
    Parse image search results from JSON embedded in HTML.

    Args:
        result: ScrapFly API response

    Returns:
        Dictionary containing image results and pagination info
    """
    content = result.content
    selector = result.selector
    results: List[SearchImageResult] = []
    data = None

    not_found = selector.css("div.not_found02")
    if not_found:
        log.info("No search results found (not_found02 element detected)")
        return {
            "results": [],
            "num_of_displayed_results": -1,
        }

    pattern = r"var\s+imageSearchTabData\s*=\s*\{"
    match = re.search(pattern, content)

    if match:
        json_start = content.index("{", match.end() - 1)
        js_str = _extract_json_from_html(content, json_start)


        try:
            if js_str:
                json_str = _js_to_json(js_str)
                data = json.loads(json_str)
                results = _parse_image_items(data.get("content", {}).get("items", []))
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            log.error(f"JSON parsing error: {e}")
            log.debug(
                f"Failed to parse JavaScript object. First 500 chars: {js_str[:500] if js_str else 'None'}"
            )

    num_of_displayed_results = len(results)

    return {
        "results": results,
        "num_of_displayed_results": num_of_displayed_results,
    }


async def scrape_web_search(
    query: str,
    max_pages: int = 3,
    sort: Optional[SortType] = None,
    period: Optional[PeriodType] = None,
    scrape_all_pages: bool = False,
) -> {}:
    """
    Scrape Naver web search with pagination.

    Args:
        query: Search term
        max_pages: Maximum number of pages to scrape (default: 10)
        sort: Sort order (sim, date, asc, dsc)
        period: Time period filter (all, 1d, 1w, 1m, 6m, 1y)

    Returns:
        List of web search results
    """
    log.info(f"Scraping web search for query: {query}")

    results = []
    first_url = _build_search_url(query, "web", sort=sort, period=period)
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(first_url, **BASE_CONFIG))
    first_page_result = parse_web_search(first_page)
    total_pages = first_page_result["max_pages"]
    results = first_page_result["results"]

    if scrape_all_pages:
        pages_to_scrape = total_pages
    else:
        pages_to_scrape = min(total_pages, max_pages)

    log.info(f"scraping {pages_to_scrape - 1} additional pages (total: {pages_to_scrape})")

    scraped_pages = 1
    if pages_to_scrape > 1:
        other_pages = [
            # the integrated results list holds 20 items per page, the web documents are some of them
            ScrapeConfig(
                _build_search_url(query, page=page, sort=sort, display=20, period=period),
                **BASE_CONFIG,
            )
            for page in range(2, pages_to_scrape + 1)
        ]
        async for result in SCRAPFLY.concurrent_scrape(other_pages):
            if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
                log.error(f"skipping a page that could not be scraped: {result}")
                continue
            results.extend(parse_web_search(result)["results"])
            scraped_pages += 1

    log.success(f"scraped {len(results)} from Naver search")
    return {"results": results, "max_pages": total_pages}


async def scrape_image_search(
    query: str,
    max_pages: int = 3,
    sort: Optional[SortType] = None,
    period: Optional[PeriodType] = None,
    scrape_all_pages: bool = False,
) -> dict[str, Any]:
    """
    Scrape Naver image search with pagination.
    Note: Naver image search doesn't have pagination info it uses scroll to load more results but we can still scraping by using start parameter in re.

    Args:
        query: Search term
        max_pages: Maximum number of pages to scrape (default: 3)
        sort: Sort order (sim, date, asc, dsc)
        period: Time period filter (all, 1d, 1w, 1m, 6m, 1y)
        scrape_all_pages: If True, scrape all available pages

    Returns:
        Dictionary with image search results and pagination info
    """
    log.info(f"Scraping image search for query: {query}")

    results: List[SearchImageResult] = []
    first_url = _build_search_url(query, search_type="image", sort=sort, period=period)
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(first_url, **BASE_CONFIG))

    first_page_result = parse_image_search(first_page)
    results = first_page_result["results"]
    api_url = _find_image_api_url(first_page)

    scraped_pages = 1

    if scrape_all_pages:
        page = 2

        while True:
            page_url = _build_image_api_url(query, page=page, sort=sort, period=period, api_url=api_url)
            # the API answers JSON, no browser needed
            page_result = await SCRAPFLY.async_scrape(
                ScrapeConfig(page_url, **{**BASE_CONFIG, "render_js": False})
            )
            page_data = parse_image_api(page_result)
            current_displayed_results = page_data["num_of_displayed_results"]

            scraped_pages += 1
            page += 1
            if current_displayed_results == -1:  # no more results
                break
            results.extend(page_data["results"])
            if scraped_pages == 20:  # safely stop after 20 pages (keeping the 20th page's results)
                break
    else:
        # scrape up to max_pages
        if max_pages > 1:
            other_pages = [
                # the API answers JSON, no browser needed
                ScrapeConfig(
                    _build_image_api_url(query, page=page, sort=sort, period=period, api_url=api_url),
                    **{**BASE_CONFIG, "render_js": False},
                )
                for page in range(2, max_pages + 1)
            ]
            async for result in SCRAPFLY.concurrent_scrape(other_pages):
                if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
                    log.error(f"skipping a page that could not be scraped: {result}")
                    continue
                scraped_pages += 1
                page_data = parse_image_api(result)
                current_displayed_results = page_data["num_of_displayed_results"]
                if current_displayed_results == -1:  # no more results
                    break
                results.extend(page_data["results"])
                if scraped_pages == 20:  # safely stop after 20 pages (keeping the 20th page's results)
                    break

    log.success(f"Scraped {len(results)} image results from Naver")
    return {"results": results}


def _parse_blog(result: ScrapeApiResponse, original_url: str) -> BlogPost:
    """Parse title and content from a blog post's iframe page."""
    sel = result.selector
    title = " ".join(sel.css("div.se-title-text ::text, .pcol1 ::text").getall()).strip()
    if not title:
        title = sel.css("meta[property='og:title']::attr(content)").get("").strip()
    content = " ".join(
        t.strip()
        for t in sel.css("div.se-main-container ::text, div#postViewArea ::text").getall()
        if t.strip()
    )
    author = sel.css("span.nick ::text, a.blog_author ::text").get()
    date = sel.css("span.se_publishDate ::text, em.se_publishDate ::text").get()
    # the src is a blurred 80px placeholder until the picture scrolls into view; data-lazy-src is the picture
    images = [
        img.attrib.get("data-lazy-src") or img.attrib.get("src")
        for img in sel.css("div.se-title-cover img, div.se-main-container .se-module-image img")
        if img.attrib.get("data-lazy-src") or img.attrib.get("src")
    ]
    category = sel.css("div.blog2_series a::text").get()

    return {
        "url": original_url,
        "title": title,
        "content": content,
        "author": author,
        "date": date,
        "images": images,
        "category": category,
    }


def _parse_news_article(result: ScrapeApiResponse) -> NewsArticle:
    """Parse title and content from a Naver news article page."""
    sel           = result.selector
    url           = str(result.config["url"])
    title         = sel.css("h2.media_end_head_headline span ::text, h2.media_end_head_headline ::text").get("").strip()
    description   = sel.css("meta[property='og:description']::attr(content)").get()
    content       = " ".join(sel.css("article#dic_area ::text").getall()).strip()
    press         = sel.css("span.media_end_head_top_press ::text, a.media_end_head_top_logo img::attr(alt)").get("").strip() or None
    date          = sel.css("._ARTICLE_DATE_TIME::attr(data-date-time)").get()
    modified_date = sel.css("._ARTICLE_MODIFY_DATE_TIME::attr(data-modify-date-time)").get()
    images        = [
        img.css("::attr(data-src)").get() or img.css("::attr(src)").get()
        for img in sel.css("article#dic_area img")
    ]
    images        = [src for src in images if src and not src.startswith("data:")]
    sections      = sel.css("em.media_end_categorize_item ::text").getall()
    origin_url    = sel.css("a.media_end_head_origin_link::attr(href)").get()
    return {
        "url": url,
        "title": title,
        "description": description,
        "content": content,
        "press": press,
        "date": date,
        "modified_date": modified_date,
        "images": images,
        "sections": sections,
        "origin_url": origin_url,
    }


async def scrape_blog_post(urls: List[str]) -> List[BlogPost]:
    """Scrape Naver blog posts concurrently."""
    log.info(f"scraping {len(urls)} blog posts")
    configs = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    results: List[BlogPost] = []
    async for result in SCRAPFLY.concurrent_scrape(configs):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a blog post that could not be scraped: {result}")
            continue
        url = str(result.config["url"])
        results.append(_parse_blog(result, url))

    log.success(f"scraped {len(results)} blog posts from Naver")
    return results


async def scrape_news_article(urls: List[str]) -> List[NewsArticle]:
    """Scrape Naver news articles concurrently."""
    log.info(f"Scraping {len(urls)} news articles")
    configs = [ScrapeConfig(url, **BASE_CONFIG) for url in urls]
    results: List[NewsArticle] = []
    async for result in SCRAPFLY.concurrent_scrape(configs):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a news article that could not be scraped: {result}")
            continue
        results.append(_parse_news_article(result))

    log.success(f"scraped {len(results)} news articles from Naver")
    return results
