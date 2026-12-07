import json
import os
from pathlib import Path
from cerberus import Validator as _Validator
from parsel import Selector
import pytest
import g2
import pprint

pp = pprint.PrettyPrinter(indent=4)

# enable cache
g2.BASE_CONFIG["cache"] = False


class Validator(_Validator):
    def _validate_min_presence(self, min_presence, field, value):
        pass  # required for adding non-standard keys to schema


def require_min_presence(items, key, min_perc=0.1):
    """check whether dataset contains items with some amount of non-null values for a given key"""
    count = sum(1 for item in items if item.get(key))
    if count < len(items) * min_perc:
        pytest.fail(
            f'inadequate presence of "{key}" field in dataset, only {count} out of {len(items)} items have it (expected {min_perc*100}%)'
        )


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(
            f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}"
        )


review_schema = {
    "author": {
        "type": "dict",
        "schema": {
            "authorName": {"type": "string", "nullable": True},
            "authorProfile": {"type": "string", "nullable": True},
            "authorPosition": {"type": "string", "nullable": True},
        },
    },
    "review": {
        "type": "dict",
        "schema": {
            "reviewData": {"type": "string"},
            "reviewRate": {"type": "float"},
            "reviewTitle": {"type": "string"},
            "reviewLikes": {"type": "string"},
            "reviewDilikes": {"type": "string"},
        },
    },
}

search_schema = {
    "name": {"type": "string"},
    "link": {"type": "string"},
    "image": {"type": "string", "nullable": True},
    "rate": {"type": "float", "nullable": True},
    "reviewsNumber": {"type": "integer", "nullable": True},
}

alternatives_schema = {
    "name": {"type": "string"},
    "link": {"type": "string"},
    "ranking": {"type": "integer"},
    "numberOfReviews": {"type": "integer"},
    "rate": {"type": "float"},
    "description": {"type": "string"},
}


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_review_scraping():
    review_data = await g2.scrape_reviews(
        url="https://www.g2.com/products/digitalocean/reviews", max_review_pages=2
    )
    validator = Validator(review_schema, allow_unknown=True)
    for item in review_data:
        validate_or_fail(item, validator)
    for k in review_schema:
        require_min_presence(
            review_data, k, min_perc=review_schema[k].get("min_presence", 0.1)
        )
    assert len(review_data) >= 20
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        review_data.sort(key=lambda x: x["review"]["reviewData"])
        (Path(__file__).parent / 'results/reviews.json').write_text(
            json.dumps(review_data, indent=2, ensure_ascii=False, default=str)
        )


def test_search_total_pages_stop_at_the_last_page_link():
    # the result count can promise more pages than the site pages through: the last ?page= link caps it
    class Page:  # the part of a search response parse_search_page reads
        def __init__(self, html):
            self.selector = Selector(text=html)

    count = "<span>Products</span><span>(12133)</span>"
    links = "".join(f'<a href="/search?query=x&page={n}">{n}</a>' for n in (2, 3, 400))
    assert g2.parse_search_page(Page(count + links))["total_pages"] == 400
    assert g2.parse_search_page(Page(count))["total_pages"] == 607


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_search_scraping():
    search_data = await g2.scrape_search(
        url="https://www.g2.com/search?query=Infrastructure", max_scrape_pages=2
    )
    validator = Validator(search_schema, allow_unknown=True)
    for item in search_data:
        validate_or_fail(item, validator)
    for k in search_schema:
        require_min_presence(
            search_data, k, min_perc=search_schema[k].get("min_presence", 0.1)
        )
    assert len(search_data) > 20
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        search_data.sort(key=lambda x: x["link"])
        (Path(__file__).parent / 'results/search.json').write_text(
            json.dumps(search_data, indent=2, ensure_ascii=False, default=str)
        )


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=5, reruns_delay=30)
async def test_alternative_scraping():
    alternatives_data = await g2.scrape_alternatives(product="digitalocean")
    validator = Validator(alternatives_schema, allow_unknown=True)
    for item in alternatives_data:
        validate_or_fail(item, validator)
    for k in alternatives_schema:
        require_min_presence(
            alternatives_data,
            k,
            min_perc=alternatives_schema[k].get("min_presence", 0.1),
        )
    assert len(alternatives_data) >= 5
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        alternatives_data.sort(key=lambda x: x["link"])
        (Path(__file__).parent / 'results/alternatives.json').write_text(
            json.dumps(alternatives_data, indent=2, ensure_ascii=False, default=str)
        )
