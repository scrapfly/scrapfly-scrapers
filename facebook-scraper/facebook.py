"""
This is an example web scraper for Facebook.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import re
import os
import json
import datetime
from typing import Dict, List, Optional
from urllib.parse import quote
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])


JS = [
    # close the login dialog; facebook does not show it on every page, so both steps are skipped when it is missing
    {"wait_for_selector": {"selector": "div[aria-label='Close']", "timeout": 3000, "ignore": True}},
    {"click": {"selector": "div[aria-label='Close']", "ignore_if_not_visible": True}},
    {"wait": 500},
    {"scroll": {"selector": "bottom"}},
]
BASE_CONFIG = {
    # bypass facebook.com web scraping blocking
    "unblocker": True,
    # set the proxy country to US
    "country": "US",
    "render_js": True,
    "js_scenario": JS,
    "proxy_pool": "public_residential_pool",
}


def parse_page(response: ScrapeApiResponse) -> Dict:
    """Parse Facebook page data from rendered HTML"""
    html = response.scrape_result["content"]
    sel = response.selector

    def og(prop: str) -> Optional[str]:
        return sel.xpath(f'//meta[@property="og:{prop}"]/@content').get()

    type_key = '"timeline_context_list_item_type":'

    def card_text(card_type: str) -> Optional[str]:
        idx = html.find(f'"{card_type}"')
        if idx == -1:
            return None
        # a card's text comes after the type of the card before it: a card without text of its own (an address
        # card that only links to the map) must not take the text of the card before it
        own = idx - len(type_key) if html.startswith(type_key, idx - len(type_key)) else idx
        previous = html.rfind(type_key, max(0, idx - 3000), own)
        start = previous + len(type_key) if previous != -1 else max(0, idx - 3000)
        texts = re.findall(r'"text":"((?:[^"\\]|\\.)*)"', html[start:idx])
        return json.loads(f'"{texts[-1]}"').replace(r"\/", "/") if texts else None
    
    def num(s: str) -> Optional[int]:
        return int(re.sub(r"\D", "", s)) if s else None

    desc = og("description") or ""
    m_likes = re.search(r"([\d,]+)\s*likes", desc)
    m_followers = re.search(r"([\d,]+)\s*followers", desc)  # the description now counts followers instead of likes
    m_talking = re.search(r"([\d,]+)\s*talking about", desc)
    m_here = re.search(r"([\d,]+)\s*were here", desc)

    # facebook serves two shapes of the page data: in both, the page id is in "delegate_page" and the category in a
    # "delegate_page" of that id (the first one can come without it); the cover photo is in one of them only
    page_id_m = re.search(r'"delegate_page":\{"id":"(\d+)"', html)
    category_m = re.search(
        r'"delegate_page":\{"id":"%s","category_name":"((?:[^"\\]|\\.)*)"' % re.escape(page_id_m.group(1)), html
    ) if page_id_m else None
    # the page's own cover_photo is the first one after its id: read it there only, as a null one must not take
    # the cover photo of another entity further down the page
    cover_at = html.find('"cover_photo":', page_id_m.start() if page_id_m else 0)
    cover_m = re.compile(
        r'"cover_photo":\{(?:"focus":\{[^}]*\},)?"photo":\{(?:"id":"\d+",)?"image":\{"uri":"([^"]+)"'
    ).match(html, cover_at) if cover_at != -1 else None
    intro_m = re.search(r'"best_description":\{"text":"([^"]+)"', html)
    page_url = og("url") or ""
    username_m = re.search(r"facebook\.com/([^/?\"]+)", page_url)

    price_raw = card_text("INTRO_CARD_BUSINESS_PRICE")
    price_m = re.search(r"Price Range\s*[\xb7·]\s*(\S+)", price_raw or "")

    rating_raw = card_text("INTRO_CARD_RATING")
    rating_m = re.search(r"(\d+)%\s*recommend\s*\(([0-9,]+)\s*reviews?\)", rating_raw or "", re.I)

    map_url_m = re.search(r'"INTRO_CARD_ADDRESS"', html)
    map_url = None
    if map_url_m:
        chunk = html[max(0, map_url_m.start() - 3000):map_url_m.start()]
        mu = re.search(r'(https?:\\/\\/maps\.google\.com[^"]+)', chunk)
        if mu:
            try:  # a JSON string: decode it whole (\/, and \u0025 that gives %2C, %28, %29...)
                map_url = json.loads(f'"{mu.group(1)}"')
            except json.JSONDecodeError:
                map_url = mu.group(1).replace("\\/", "/").replace("\\u00252C", "%2C")

    social = list(dict.fromkeys(
        u.replace("\\/", "/").encode().decode("unicode_escape")
        for u in re.findall(
            r'"url":"(https:\\/\\/(?:www\\.)?(?:instagram|twitter|x|youtube|linkedin|tiktok|pinterest)[^"]+)"',
            html,
        )
        if "l.php" not in u
    ))

    return {
        "name": (og("title") or "").split(" | ")[0].strip() or None,
        "username": username_m.group(1) if username_m else None,
        "url": page_url or None,
        "page_id": page_id_m.group(1) if page_id_m else None,
        "category": json.loads(f'"{category_m.group(1)}"') if category_m else None,
        "intro": intro_m.group(1) if intro_m else None,
        "likes": num(m_likes.group(1)) if m_likes else None,
        "followers": num(m_followers.group(1)) if m_followers else None,
        "talking_about": num(m_talking.group(1)) if m_talking else None,
        "were_here": num(m_here.group(1)) if m_here else None,
        "phone": card_text("INTRO_CARD_PROFILE_PHONE"),
        "email": card_text("INTRO_CARD_PROFILE_EMAIL"),
        "website": card_text("INTRO_CARD_WEBSITE"),
        "address": card_text("INTRO_CARD_ADDRESS"),
        "address_map_url": map_url,
        "price_range": price_m.group(1) if price_m else None,
        "recommend_percent": float(rating_m.group(1)) if rating_m else None,
        "review_count": num(rating_m.group(2)) if rating_m else None,
        "confirmed_owner": bool(card_text("INTRO_CARD_CONFIRMED_OWNER_LABEL")),
        "profile_picture_url": og("image"),
        "cover_photo_url": cover_m.group(1).replace("\\/", "/") if cover_m else None,
        "social_links": social or None,
    }


def parse_marketplace_listing(response: ScrapeApiResponse) -> List[Dict]:
    """parse marketplace listing data from HTML by extracting JSON from script tags"""

    def find_listings(obj, depth=0):
        """Recursively find all marketplace listing objects"""
        if depth > 50:
            return []
        if isinstance(obj, dict):
            results = [obj] if obj.get("__typename") in ["GroupCommerceProductItem", "MarketplaceProductItem"] else []
            return results + [item for value in obj.values() for item in find_listings(value, depth + 1)]
        return [
            item for sublist in (obj if isinstance(obj, list) else []) for item in find_listings(sublist, depth + 1)
        ]

    scripts = re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', response.content, re.DOTALL)
    all_listings = []
    for script in scripts:
        try:
            all_listings.extend(find_listings(json.loads(script)))
        except (json.JSONDecodeError, Exception):
            continue

    parsed_listings = []
    for listing in all_listings:
        geocode = listing.get("location", {}).get("reverse_geocode", {})
        city, state = geocode.get("city", ""), geocode.get("state", "")
        location = f"{city}, {state}" if city and state else (city or state)

        parsed_listing = {
            "id": listing.get("id"),
            "title": listing.get("marketplace_listing_title"),
            # the price moved from formatted_price.text to listing_price.formatted_amount
            "price": (listing.get("formatted_price") or {}).get("text")
            or (listing.get("listing_price") or {}).get("formatted_amount", "N/A"),
            "location": location,
            "is_sold": listing.get("is_sold", False),
            "is_pending": listing.get("is_pending", False),
            "creation_time": listing.get("creation_time"),
        }

        if seller_data := listing.get("marketplace_listing_seller"):
            parsed_listing["seller"] = {"name": seller_data.get("name"), "id": seller_data.get("id")}
        if image := listing.get("primary_listing_photo", {}).get("image"):
            parsed_listing["image_url"] = image.get("uri")
        if delivery_types := listing.get("delivery_types"):
            parsed_listing["delivery_types"] = delivery_types
        if category_id := listing.get("marketplace_listing_category_id"):
            parsed_listing["category_id"] = category_id

        parsed_listings.append(parsed_listing)

    log.success(f"parsed {len(parsed_listings)} marketplace listings from the page")
    return parsed_listings


def parse_event(response: ScrapeApiResponse) -> List[Dict]:
    """parse event data from HTML by extracting JSON from script tags"""

    def find_events(obj):
        """Recursively find all Event objects"""
        if isinstance(obj, dict):
            results = [obj] if obj.get("__typename") == "Event" else []
            return results + [item for value in obj.values() for item in find_events(value)]
        return [item for sublist in (obj if isinstance(obj, list) else []) for item in find_events(sublist)]

    scripts = re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', response.content, re.DOTALL)
    all_events = []
    for script in scripts:
        try:
            all_events.extend(find_events(json.loads(script)))
        except (json.JSONDecodeError, Exception):
            continue

    # the same event can appear several times in the page (a full copy or short copies), keep its most complete copy
    events_by_id = {}
    for event in all_events:
        known = events_by_id.get(event.get("id"))
        if known is None or len(event) > len(known):
            events_by_id[event.get("id")] = event

    parsed_events = []
    for event in events_by_id.values():
        event_place = event.get("event_place") or {}
        place_name = (event_place.get("contextual_name") or "").strip()
        if not place_name and not event.get("is_online"):
            place_name = (event_place.get("name") or "").strip()
        # online events have no place name (event pages give them an empty "Online event" place)
        location = place_name or ("Online Event" if event.get("is_online") else "")
        raw_title = event.get("name")
        title = raw_title.strip() if isinstance(raw_title, str) else raw_title

        parsed_event = {
            "id": event.get("id"),
            "title": title,
            # event pages keep the short date in start_time_formatted, search results in day_time_sentence
            "date": event.get("start_time_formatted") or event.get("day_time_sentence"),
            "location": location,
            "url": event.get("url") or event.get("eventUrl"),
            "start_timestamp": event.get("start_timestamp"),
            "is_online": event.get("is_online", False),
            "event_kind": event.get("event_kind"),
            "is_past": event.get("is_past", False),
            "is_happening_now": event.get("is_happening_now", False),
            "is_hosted_by_ticket_master": event.get("is_hosted_by_ticket_master", False),
        }

        if event_place:
            parsed_event["location_details"] = {"name": place_name or None, "id": event_place.get("id")}
        cover = event.get("cover_photo") or (event.get("cover_media_renderer") or {}).get("cover_photo") or {}
        if photo := cover.get("photo"):
            parsed_event["cover_photo"] = {
                "url": (photo.get("eventImage") or photo.get("full_image") or {}).get("uri"),
                "accessibility_caption": photo.get("accessibility_caption"),
                "id": photo.get("id"),
            }
        if social_context := event.get("social_context"):
            parsed_event["social_context"] = social_context.get("text")
        if price_range := (event.get("ticketing_context_row") or {}).get("price_range_text"):
            parsed_event["price_range"] = price_range

        parsed_events.append(parsed_event)

    log.success(f"parsed {len(parsed_events)} events from the page")
    return parsed_events


async def scrape_facebook_events(event_name: str = "New York, NY", attempts: int = 3) -> List[Dict]:
    log.info(f"scraping Facebook Events for event: {event_name}")

    # build events URL with location
    url = f"https://www.facebook.com/events/search?q={quote(event_name)}"
    events = []
    seen_degraded = False
    for attempt in range(attempts + 3):
        if attempt >= attempts and events:
            break
        try:
            result = await SCRAPFLY.async_scrape(
                ScrapeConfig(
                    url=url,
                    **BASE_CONFIG,
                )
            )
        except ScrapflyError as error:
            if not events:
                raise
            log.warning(f"event search retry failed (attempt {attempt + 1}), keeping {len(events)} events: {error}")
            continue

        # Parse events from the response
        candidate = parse_event(result)
        # facebook sometimes answers a search with its "We didn't find any results" page or a degraded
        # "This page isn't available right now" error view, though the next load finds the full list
        is_unavailable = bool(
            result.selector.xpath(
                '//*[@role="main"]//h2[starts-with(normalize-space(.), "This page isn")]'
                '[contains(., "available right now")]'
            )
        )
        is_no_results = not candidate and (
            "find any results" in result.content or '"serpResponse":{"results":{"edges":[]' in result.content
        )
        if candidate and not is_unavailable:
            events = candidate
            break
        if not (is_unavailable or is_no_results or seen_degraded):
            log.warning(f"event search returned 0 events without a known error page (attempt {attempt + 1})")
            break
        seen_degraded = True
        if len(candidate) > len(events):
            events = candidate
        log.warning(f"event search got a degraded page ({len(candidate)} events, attempt {attempt + 1})")

    # facebook does not always send the event details (date, place) with the search results,
    # in that case they are read from each event's own page
    missing = {event["id"]: event for event in events if not event["date"] and event["url"]}
    if missing:
        log.info(f"scraping {len(missing)} event pages for details missing from the search results")
        to_scrape = [ScrapeConfig(event["url"], **BASE_CONFIG) for event in missing.values()]
        async for response in SCRAPFLY.concurrent_scrape(to_scrape):
            if not isinstance(response, ScrapeApiResponse):
                continue
            # repeating events open on the page of their next date: /events/<event id>/<date id>/
            ids = re.search(r"/events/(\d+)/(?:(\d+)/)?", response.scrape_result["url"])
            if not ids or ids.group(1) not in missing:
                continue
            page_id = ids.group(2) or ids.group(1)
            details = next((item for item in parse_event(response) if item["id"] == page_id and item["date"]), None)
            if details:
                # keep the id and link of the search result, take the other details from the event page
                details.pop("id"), details.pop("url")
                missing[ids.group(1)].update(details)

    log.success(f"scraped {len(events)} events from {event_name}")
    return events


async def scrape_marketplace_listings(query: str = "electronics") -> List[Dict]:
    """Scrape Facebook Marketplace listings for a specific query"""
    log.info(f"scraping Facebook Marketplace listings for query: {query}")

    # build marketplace URL with location
    url = f"https://www.facebook.com/marketplace/search/?query={quote(query)}"
    result = await SCRAPFLY.async_scrape(
        ScrapeConfig(
            url=url,
            **BASE_CONFIG,
        )
    )
    listings = parse_marketplace_listing(result)

    log.success(f"scraped {len(listings)} marketplace listings from {query}")
    return listings


async def scrape_facebook_page(page_urls: list[str]) -> list[Dict]:
    """Scrape a Facebook page and return a FacebookPage"""
    results = []
    for url in page_urls:
        result = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
        results.append(parse_page(result))
    return results


def parse_group_posts(response: ScrapeApiResponse) -> List[Dict]:
    """Parse Facebook group posts from rendered HTML"""
    html = response.scrape_result["content"]
    sel = response.selector

    group_name = (sel.xpath('//meta[@property="og:title"]/@content').get() or "").split(" | ")[0].strip() or None
    group_url = sel.xpath('//meta[@property="og:url"]/@content').get()

    def find(obj, typename, depth=0):
        if depth > 60 or not isinstance(obj, (dict, list)):
            return []
        if isinstance(obj, list):
            return [r for el in obj for r in find(el, typename, depth + 1)]
        res = [obj] if obj.get("__typename") == typename else []
        return res + [r for v in obj.values() for r in find(v, typename, depth + 1)]

    def find_posts(obj, depth=0):
        if depth > 60 or not isinstance(obj, (dict, list)):
            return []
        if isinstance(obj, list):
            return [r for el in obj for r in find_posts(el, depth + 1)]
        is_post = obj.get("__typename") == "Story" or (obj.get("post_id") and obj.get("comet_sections"))
        return ([obj] if is_post else []) + [r for v in obj.values() for r in find_posts(v, depth + 1)]

    def find_comments(obj, depth=0):
        """Find comment nodes that have both preferred_body and an author renderer."""
        if depth > 60 or not isinstance(obj, (dict, list)):
            return []
        if isinstance(obj, list):
            return [r for el in obj for r in find_comments(el, depth + 1)]
        res = [obj] if (obj.get("preferred_body") and obj.get("comet_comment_author_name_and_badges_renderer")) else []
        return res + [r for v in obj.values() for r in find_comments(v, depth + 1)]

    stories, feedback, comments = {}, {}, {}

    def collect(data):
        """keep the posts, feedback and comments found in one embedded JSON document"""
        # posts are "Story" nodes, or untyped nodes carrying post_id + comet_sections (most posts on current pages);
        # the same post appears several times with different fields, so keep the union per post_id
        for s in find_posts(data):
            if pid := s.get("post_id"):
                stories.setdefault(pid, []).append(s)

        for r in find(data, "UnauthenticatedUCometUFISummaryAndActionsRenderer"):
            fb = r.get("feedback") or {}
            if tid := fb.get("subscription_target_id"):
                feedback[tid] = fb

        for node in find_comments(data):
            c = (node.get("comet_comment_author_name_and_badges_renderer") or {}).get("comment") or {}
            parent = (c.get("parent_feedback") or {}).get("share_fbid")
            if not parent:
                continue
            comments.setdefault(parent, []).append({
                "author": (c.get("user") or {}).get("name"),
                "text": (node.get("preferred_body") or {}).get("text"),
            })

    for script in re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', html, re.DOTALL):
        try:
            data = json.loads(script)
        except (json.JSONDecodeError, Exception):
            continue
        collect(data)

    # the page embeds its first posts only and asks the feed for more while it scrolls: read those answers too
    # (each answer is several JSON documents, one per line)
    for call in (response.scrape_result.get("browser_data") or {}).get("xhr_call") or []:
        if "GroupsCometFeedRegularStoriesPaginationQuery" not in f"{call.get('headers')}{call.get('body')}":
            continue
        for line in ((call.get("response") or {}).get("body") or "").splitlines():
            try:
                collect(json.loads(line))
            except json.JSONDecodeError:
                continue

    def message_of(node):
        """the post text: under content.story on "Story" nodes, one level up on untyped nodes"""
        for path in (
            ("content", "story", "comet_sections", "message", "story", "message"),
            ("content", "story", "comet_sections", "message_container", "story", "message"),  # rich-text posts
            ("message", "story", "message"),
            ("message_container", "story", "message"),
        ):
            m = node.get("comet_sections") or {}
            for key in path:
                m = (m.get(key) or {}) if isinstance(m, dict) else {}
            if m.get("text"):
                return m.get("text"), m.get("ranges") or []
        return None, []

    results = []
    for post_id, nodes in stories.items():
        # the same post appears in several nodes with different fields: take each field from the first node that has it
        story = {}
        for node in nodes:
            story.update({k: v for k, v in node.items() if v is not None and k not in story})
        actors = story.get("actors") or []
        ct = story.get("creation_time")

        msg, msg_ranges = next(((t, r) for t, r in map(message_of, nodes) if t), (None, []))

        fb = feedback.get(str(post_id)) or {}
        
        cr = fb.get("comment_rendering_instance") or {}

        media_urls, link_title, link_url = [], None, None
        for att in story.get("attachments") or []:
            ad = (att.get("styles") or {}).get("attachment") or {}
            for node in (ad.get("all_subattachments") or {}).get("nodes") or []:
                if uri := ((node.get("media") or {}).get("image") or {}).get("uri"):
                    media_urls.append(uri)
            img = (ad.get("media") or {}).get("photo_image") or (ad.get("media") or {}).get("image") or {}
            if uri := img.get("uri"):
                media_urls.append(uri)
            if isinstance(ad.get("title"), dict) and ad["title"].get("text"):
                link_title, link_url = ad["title"]["text"], ad.get("url")

        results.append({
            "post_url": story.get("permalink_url") or story.get("url"),
            "group": group_name,
            "group_url": group_url,
            "posted_at": datetime.datetime.fromtimestamp(ct, datetime.timezone.utc).isoformat().replace("+00:00", "Z") if ct else None,
            "text": msg,
            "author": actors[0].get("name") if actors else None,
            "reactions": (fb.get("reaction_count") or {}).get("count"),
            "comments": (cr.get("comments") or {}).get("total_count") or fb.get("total_comment_count"),
            "shares": (fb.get("share_count") or {}).get("count"),
            "link_title": link_title,
            "link_url": link_url,
            "media": media_urls or None,
            "mentions": [r["entity"]["name"] for r in msg_ranges if r.get("entity", {}).get("__typename") == "User" and r["entity"].get("name")] or None,
            "top_comments": comments.get(str(post_id)) or None,
        })

    log.success(f"parsed {len(results)} group posts from {group_url}")
    return results


async def scrape_group_posts(group_urls: List[str]) -> List[Dict]:
    """Scrape posts from one or more public Facebook groups"""
    all_posts = []
    for url in group_urls:
        log.info(f"scraping Facebook group posts from {url}")
        result = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
        posts = parse_group_posts(result)
        all_posts.extend(posts)
        log.success(f"scraped {len(posts)} posts from {url}")
    return all_posts
