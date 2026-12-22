from cerberus import Validator
from parsel import Selector
import pytest
import facebook
import pprint

pp = pprint.PrettyPrinter(indent=4)

facebook.BASE_CONFIG["cache"] = False


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}")


page_schema = {
    "name": {"type": "string"},
    "username": {"type": "string"},
    "url": {"type": "string"},
    "page_id": {"type": "string"},
    "category": {"type": "string"},
    "intro": {"type": "string", "nullable": True},
    "likes": {"type": "integer", "nullable": True, "min": 0},
    "talking_about": {"type": "integer", "nullable": True},
    "were_here": {"type": "integer", "nullable": True},
    "phone": {"type": "string", "nullable": True},
    "email": {"type": "string", "nullable": True},
    "website": {"type": "string", "nullable": True},
    "address": {"type": "string", "nullable": True},
    "address_map_url": {"type": "string", "nullable": True},
    "price_range": {"type": "string", "nullable": True},
    "recommend_percent": {"type": "float", "nullable": True},
    "review_count": {"type": "integer", "nullable": True, "min": 0},
    "confirmed_owner": {"type": "boolean"},
    "profile_picture_url": {"type": "string", "nullable": True},
    "cover_photo_url": {"type": "string", "nullable": True},
    "social_links": {"type": "list", "nullable": True, "schema": {"type": "string"}},
}


marketplace_listing_schema = {
    "id": {"type": "string"},
    "title": {"type": "string"},
    "price": {"type": "string"},
    "location": {"type": "string"},
    "is_sold": {"type": "boolean"},
    "is_pending": {"type": "boolean"},
    "creation_time": {"type": ["string", "integer"], "nullable": True},
    "image_url": {"type": "string", "nullable": True},
    "delivery_types": {"type": "list", "nullable": True, "schema": {"type": "string"}},
    "category_id": {"type": "string", "nullable": True},
    "seller": {
        "type": "dict",
        "nullable": True,
        "schema": {
            "name": {"type": "string"},
            "id": {"type": "string", "nullable": True},
        },
    },
}

group_post_schema = {
    "post_url": {"type": "string", "nullable": True},
    "group": {"type": "string"},
    "group_url": {"type": "string"},
    "posted_at": {"type": "string", "nullable": True},
    "text": {"type": "string", "nullable": True},
    "author": {"type": "string"},
    "reactions": {"type": "integer", "nullable": True},
    "comments": {"type": "integer", "nullable": True},
    "shares": {"type": "integer", "nullable": True},
    "link_title": {"type": "string", "nullable": True},
    "link_url": {"type": "string", "nullable": True},
    "media": {"type": "list", "nullable": True, "schema": {"type": "string"}},
    "mentions": {"type": "list", "nullable": True, "schema": {"type": "string"}},
    "top_comments": {
        "type": "list",
        "nullable": True,
        "schema": {
            "type": "dict",
            "schema": {
                "author": {"type": "string", "nullable": True},
                "text": {"type": "string", "nullable": True},
            },
        },
    },
}


event_schema = {
    "id": {"type": "string"},
    "title": {"type": "string"},
    "date": {"type": "string"},
    "location": {"type": "string"},
    "url": {"type": "string"},
    "start_timestamp": {"type": "integer", "nullable": True},
    "is_online": {"type": "boolean"},
    "event_kind": {"type": "string", "nullable": True},
    "is_past": {"type": "boolean"},
    "is_happening_now": {"type": "boolean"},
    "is_hosted_by_ticket_master": {"type": "boolean"},
    "location_details": {
        "type": "dict",
        "nullable": True,
        "schema": {
            "name": {"type": "string", "nullable": True},
            "id": {"type": "string", "nullable": True},
        },
    },
    "cover_photo": {
        "type": "dict",
        "nullable": True,
        "schema": {
            "url": {"type": "string", "nullable": True},
            "accessibility_caption": {"type": "string", "nullable": True},
            "id": {"type": "string", "nullable": True},
        },
    },
    "social_context": {"type": "string", "nullable": True},
    "price_range": {"type": "string", "nullable": True},
}


def test_page_parsing_reads_both_shapes_of_the_page_data():
    # facebook serves the page data in two shapes: the cover photo is in one of them only
    class Page:  # the part of a page response parse_page reads
        def __init__(self, html):
            self.scrape_result = {"content": html}
            self.selector = Selector(text=html)

    name = '"category_name":"Media\\/news company","name":"BBC News","profile_picture_uri":"https:\\/\\/p.jpg"'
    # another entity's category, name and picture come first: the page's are in its own "delegate_page"
    other = '"related":{"category_name":"Shopping","name":"Other","profile_picture_uri":"https:\\/\\/o.jpg"},'
    with_cover = (
        '<html><script>{' + other + '"delegate_page":{"id":"228735667216",' + name + '},'
        '"cover_photo":{"focus":{"x":0.5,"y":0.5},"photo":{"id":"1","image":{"uri":"https:\\/\\/c.jpg"}}}}</script></html>'
    )
    without_cover = (
        '<html><script>{' + other + '"delegate_page":{"id":"228735667216","pamv_comms_data":null},"cover_photo":null,'
        '"page":{"delegate_page":{"id":"228735667216",' + name + '}},'
        '"other":{"cover_photo":{"photo":{"image":{"uri":"https:\\/\\/other.jpg"}}}}}</script></html>'
    )
    page = facebook.parse_page(Page(with_cover))
    assert (page["page_id"], page["category"], page["cover_photo_url"]) == (
        "228735667216", "Media/news company", "https://c.jpg"
    )
    page = facebook.parse_page(Page(without_cover))
    assert (page["page_id"], page["category"], page["cover_photo_url"]) == ("228735667216", "Media/news company", None)


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_page_scraping():
    """Test scraping Facebook pages"""
    pages_data = await facebook.scrape_facebook_page(
        page_urls=[
            "https://www.facebook.com/bbcnews",
            "https://www.facebook.com/adidas",
            "https://www.facebook.com/copperkettleyqr",
        ]
    )
    validator = Validator(page_schema, allow_unknown=True)
    for item in pages_data:
        validate_or_fail(item, validator)
        # a card without text of its own must not take the text of the card before it ("Page · <category>")
        for field in ("address", "phone", "email", "website"):
            assert not (item.get(field) or "").startswith("Page \u00b7"), f"{field} took another card's text: {item[field]}"
        assert "\\u00" not in (item.get("address_map_url") or ""), f"undecoded map url: {item['address_map_url']}"
    assert len(pages_data) >= 1


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_marketplace_scraping():
    """Test scraping Facebook Marketplace listings"""
    marketplace_data = await facebook.scrape_marketplace_listings(query="electronics")
    validator = Validator(marketplace_listing_schema, allow_unknown=True)
    for item in marketplace_data:
        assert validator.validate(item), {"item": item, "errors": validator.errors}

    assert len(marketplace_data) >= 1


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_events_scraping():
    """Test scraping Facebook Events"""
    # "concert" returned events in every load we tried; a city like "New York, NY" sometimes gets
    # facebook's "We didn't find any results" page
    events_data = await facebook.scrape_facebook_events(event_name="concert")
    validator = Validator(event_schema, allow_unknown=True)
    for item in events_data:
        assert validator.validate(item), {"item": item, "errors": validator.errors}

    assert len(events_data) >= 1


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_group_posts_scraping():
    """Test scraping Facebook group posts"""
    group_data = await facebook.scrape_group_posts(
        group_urls=[
            "https://www.facebook.com/groups/instantpotcommunity",
            "https://www.facebook.com/groups/dotnetdevelopers",
            "https://www.facebook.com/groups/airfryerrecipesuk",
        ]
    )
    validator = Validator(group_post_schema, allow_unknown=True)
    for item in group_data:
        validate_or_fail(item, validator)
    assert len(group_data) >= 1
