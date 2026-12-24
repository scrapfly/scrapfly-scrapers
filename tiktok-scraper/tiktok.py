"""
This is an example web scraper for TikTok.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
import jmespath
from typing import Dict, List
from urllib.parse import quote
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass tiktok.com web scraping blocking
    "unblocker": True,
    "country": "AU",
    "proxy_pool": "public_residential_pool",
}


def parse_post(response: ScrapeApiResponse) -> Dict:
    """parse hidden post data from HTML"""
    selector = response.selector
    data = selector.xpath("//script[@id='__UNIVERSAL_DATA_FOR_REHYDRATION__']/text()").get()
    video_detail = json.loads(data)["__DEFAULT_SCOPE__"]["webapp.video-detail"]
    if "itemInfo" not in video_detail:
        # an unknown video id has only a status, e.g. {"statusCode": 10204, "statusMsg": "item doesn't exist"}
        raise ValueError(f"tiktok.com has no post data for {response.context['url']}: {video_detail.get('statusMsg')}")
    post_data = video_detail["itemInfo"]["itemStruct"]
    parsed_post_data = jmespath.search(
        """{
        id: id,
        desc: desc,
        createTime: createTime,
        video: video.{duration: duration, ratio: ratio, cover: cover, playAddr: playAddr, downloadAddr: downloadAddr, bitrate: bitrate},
        author: author.{id: id, uniqueId: uniqueId, nickname: nickname, avatarLarger: avatarLarger, signature: signature, verified: verified},
        stats: stats,
        locationCreated: locationCreated,
        diversificationLabels: diversificationLabels,
        suggestedWords: suggestedWords,
        contents: contents[].{textExtra: textExtra[].{hashtagName: hashtagName}}
        }""",
        post_data,
    )
    return parsed_post_data


async def scrape_posts(urls: List[str]) -> List[Dict]:
    """scrape tiktok posts data from their URLs"""
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG, render_js=True) for url in urls]
    data = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        try:
            post_data = parse_post(response)
        except ValueError as e:  # e.g. a video id tiktok does not know
            log.error(f"skipping a post: {e}")
            continue
        data.append(post_data)
    log.success(f"scraped {len(data)} posts from post pages")
    return data


def parse_comments(response: ScrapeApiResponse) -> List[Dict]:
    """parse comments data from the API response"""
    data = None
    _xhr_calls = response.scrape_result["browser_data"]["xhr_call"]
    comment_call = [f for f in _xhr_calls if "/api/comment/list/" in f["url"]]
    for xhr in comment_call:
        if not xhr["response"]:
            continue
        data = json.loads(xhr["response"]["body"])
        break

    if not data:
        raise Exception("Comment XHR data not found")

    comments_data = data["comments"]
    parsed_comments = []
    # refine the comments with JMESPath
    for comment in comments_data:
        result = jmespath.search(
            """{
            text: text,
            comment_language: comment_language,
            digg_count: digg_count,
            reply_comment_total: reply_comment_total,
            author_pin: author_pin,
            create_time: create_time,
            cid: cid,
            nickname: user.nickname,
            unique_id: user.unique_id,
            aweme_id: aweme_id
            }""",
            comment,
        )
        parsed_comments.append(result)
    return parsed_comments


async def scrape_comments(post_url: str) -> List[Dict]:
    """scrape comments from tiktok posts from xhr call parsing"""
    log.info("scraping the post page for the comment data")
    open_comments_script = """
        const wait = ms => new Promise(r => setTimeout(r, ms));
        const xpath = xp => document.evaluate(xp, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
        const start = Date.now();
        const clicked = [];
        while (Date.now() - start < 25000) {
            if (xpath("//*[@data-e2e='comment-level-1']")) {
                await wait(1000);
                return {ok: true, clicked, count: document.querySelectorAll("[data-e2e='comment-level-1']").length};
            }
            const tab = xpath("//span[@data-testid='tux-web-text' and text()='Comments']");
            if (tab && !clicked.includes('tab')) {
                tab.click();
                clicked.push('tab');
                await wait(1500);
                continue;
            }
            const icon = xpath("//*[@data-e2e='comment-icon']");
            if (icon && !clicked.includes('icon')) {
                icon.click();
                clicked.push('icon');
                await wait(1500);
                continue;
            }
            await wait(500);
        }
        return {ok: false, clicked, title: document.title};
    """
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            post_url,
            **BASE_CONFIG,
            render_js=True,
            rendering_stage="complete",
            timeout=120000,
            retry=False,
            # open the comments tab/panel to trigger the /api/comment/list/ XHR call
            js_scenario=[
                {"execute": {"script": open_comments_script, "timeout": 35000}},
            ],
        )
    )

    data = parse_comments(response)
    log.success(f"scraped {len(data)} comments from the post with the URL {post_url}")
    return data


def parse_profile(response: ScrapeApiResponse):
    """parse profile data from hidden scripts on the HTML"""
    selector = response.selector
    data = selector.xpath("//script[@id='__UNIVERSAL_DATA_FOR_REHYDRATION__']/text()").get()
    profile_data = json.loads(data)["__DEFAULT_SCOPE__"]["webapp.user-detail"]["userInfo"]
    return profile_data


async def scrape_profiles(urls: List[str]) -> List[Dict]:
    """scrape tiktok profiles data from their URLs"""
    to_scrape = [ScrapeConfig(url, **BASE_CONFIG, render_js=True, wait_for_selector="#__UNIVERSAL_DATA_FOR_REHYDRATION__") for url in urls]
    data = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        profile_data = parse_profile(response)
        data.append(profile_data)
    log.success(f"scraped {len(data)} profiles from profile pages")
    return data


def parse_search(response: ScrapeApiResponse) -> List[Dict]:
    """parse search data from XHR calls"""
    # extract the xhr calls and extract the ones for search results
    _xhr_calls = response.scrape_result["browser_data"]["xhr_call"]
    search_calls = [c for c in _xhr_calls if "/api/search/general/full/" in c["url"]]
    search_data = []
    for search_call in search_calls:
        try:
            data = json.loads(search_call["response"]["body"])["data"]
        except Exception as e:
            log.error(f"Failed to parse search data from XHR call: {e}")
            continue
        search_data.extend(data)

    # parse all the data using jmespath
    parsed_search = []
    seen_ids = set()
    for item in search_data:
        if item["type"] == 1:  # get the item if it was item only
            # the same results can be loaded twice while the page scrolls: keep each video once
            if item["item"].get("id") in seen_ids:
                continue
            seen_ids.add(item["item"].get("id"))
            result = jmespath.search(
                """{
                id: id,
                desc: desc,
                createTime: createTime,
                video: video,
                author: author,
                stats: stats,
                authorStats: authorStats
                }""",
                item["item"],
            )
            result["type"] = item["type"]
            parsed_search.append(result)
    return parsed_search


async def scrape_search(keyword: str) -> List[Dict]:
    """scrape tiktok search data by scrolling the search page"""
    scroll_script = """
        const wait = ms => new Promise(r => setTimeout(r, ms));
        const start = Date.now();
        // wait for search items to render; abort early if a login wall blocks search
        while (Date.now() - start < 15000) {
            if (document.querySelector("[data-e2e='search_top-item'], [data-e2e='search-card-desc']")) break;
            if (document.querySelector("#loginModalContentContainer")) {
                return {blocked: true};
            }
            await wait(500);
        }
        if (!document.querySelector("[data-e2e='search_top-item'], [data-e2e='search-card-desc']")) {
            return {blocked: true};
        }
        const main = document.querySelector('main');
        const page = document.scrollingElement || document.body;
        const target = (main && main.scrollHeight > main.clientHeight + 50) ? main : page;
        const heights = [target.scrollHeight];
        let idle = 0;
        for (let i = 0; i < 10 && idle < 2 && Date.now() - start < 29000; i++) {
            if (target === page) {
                window.scrollBy(0, -400);
                await wait(300);
                window.scrollTo(0, page.scrollHeight);
            } else {
                target.scrollTop = Math.max(0, target.scrollTop - 400);
                await wait(300);
                target.scrollTop = target.scrollHeight;
            }
            await wait(2500);
            const h = target.scrollHeight;
            heights.push(h);
            idle = h > heights[heights.length - 2] ? 0 : idle + 1;
        }
        return heights;
    """
    js_scenario = [
        {"execute": {"script": scroll_script, "timeout": 35000}},
    ]
    url = f"https://www.tiktok.com/search?q={quote(keyword)}"
    log.info(f"scraping search page with the URL {url} for search data")
    data: List[Dict] = []
    # TikTok intermittently gates search behind a login modal or captcha depending on IP/session;
    # retry with a fresh residential proxy when no search results are returned
    for attempt in range(1, 5):
        response = await SCRAPFLY.async_scrape(
            ScrapeConfig(
                url,
                unblocker=True,
                proxy_pool="public_residential_pool",
                country="AU",
                render_js=True,
                auto_scroll=True,
                retry=False,
                timeout=120000,
                rendering_wait=5000,
                js_scenario=js_scenario,
                debug=True,
            )
        )
        data = parse_search(response)
        if data:
            break
        log.warning(f"search attempt {attempt} returned 0 results for keyword: {keyword}, retrying")
    log.success(f"scraped {len(data)} search results for keyword: {keyword}")
    return data


def parse_channel(response: ScrapeApiResponse):
    """parse channel video data from XHR calls"""
    # extract the xhr calls and extract the ones for videos
    _xhr_calls = response.scrape_result["browser_data"]["xhr_call"]
    post_calls = [c for c in _xhr_calls if "/api/post/item_list/" in c["url"]]
    channel_data = []
    failed_statuses = []
    for post_call in post_calls:
        try:
            data = json.loads(post_call["response"]["body"])["itemList"]
        except Exception:
            # the page asks for the same posts again by itself when a post list request is not answered
            # with posts (e.g. status 429 "ratelimit triggered"), so skip that call and read the others
            failed_statuses.append(str((post_call["response"] or {}).get("status")))
            continue
        channel_data.extend(data)
    if failed_statuses and not channel_data:
        raise ValueError(
            f"tiktok.com answered the post list request with status {', '.join(failed_statuses)} "
            f"instead of posts: {response.context['url']}"
        )
    # parse all the data using jmespath
    parsed_data = []
    seen_ids = set()
    for post in channel_data:
        # the same posts can be loaded twice (the page asks again after a refused request): keep each post once
        if post.get("id") in seen_ids:
            continue
        seen_ids.add(post.get("id"))
        result = jmespath.search(
            """{
            createTime: createTime,
            desc: desc,
            id: id,
            stats: stats,
            contents: contents[].{desc: desc, textExtra: textExtra[].{hashtagName: hashtagName}}
            }""",
            post,
        )
        parsed_data.append(result)
    return parsed_data


async def scrape_channel(url: str) -> List[Dict]:
    """scrape video data from a channel (profile with videos)"""
    # js code for scrolling down: every round scrolls to the bottom and waits for more posts to load.
    # It stops when two rounds in a row did not make the page longer (no more posts), after 10 rounds
    # or after 27 seconds, so the step always ends before its 35 seconds timeout
    scroll_script = """
        const wait = ms => new Promise(r => setTimeout(r, ms));
        const page = document.scrollingElement || document.body;
        const start = Date.now();
        const heights = [page.scrollHeight];
        let idle = 0;
        for (let i = 0; i < 10 && idle < 2 && Date.now() - start < 27000; i++) {
            // step up first, so the page really moves even when it is already at the bottom
            window.scrollBy(0, -400);
            await wait(300);
            window.scrollTo(0, page.scrollHeight);
            await wait(2700);
            heights.push(page.scrollHeight);
            idle = heights[i + 1] > heights[i] ? 0 : idle + 1;
        }
        return heights;
    """
    js = [
        {"wait_for_selector": {"selector": "main", "state": "visible", "timeout": 10000}},
        {"execute": {"script": scroll_script, "timeout": 35000}},
    ]
    log.info(f"scraping channel page with the URL {url} for post data")
    response = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url,
            unblocker=True,
            country="AU",
            proxy_pool="public_residential_pool",
            rendering_wait=15000,
            render_js=True,
            auto_scroll=True,
            timeout=120000,
            retry=False,
            js_scenario=js,
            debug=True,
        )
    )
    data = parse_channel(response)
    log.success(f"scraped {len(data)} posts data")
    return data
