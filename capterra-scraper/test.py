import pytest
from cerberus import Validator
import pprint

import capterra

pp = pprint.PrettyPrinter(indent=4)



def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(
            f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}"
        )


category_product_schema = {
    "product_id": {"type": "string"},
    "name": {"type": "string"},
    "url": {"type": "string"},
    "reviews_url": {"type": "string"},
    "logo": {"type": "string", "nullable": True},
    "rating": {"type": "float", "nullable": True, "min": 0, "max": 5},
    "review_count": {"type": "integer", "nullable": True, "min": 0},
    "rating_breakdown": {"type": "dict"},
    "description": {"type": "string", "nullable": True},
    "features": {"type": "list"},
}

review_schema = {
    "title": {"type": "string", "required": True, "minlength": 1},
    "date": {"type": "string", "nullable": True},
    "reviewer_name": {"type": "string", "required": True, "minlength": 1},
    "reviewer_role": {"type": "string", "nullable": True},
    "reviewer_industry": {"type": "string", "nullable": True},
    "reviewer_usage_duration": {"type": "string", "nullable": True},
    "reviewer_avatar": {"type": "string", "nullable": True},
    "ratings": {
        "type": "dict",
        "schema": {
            "overall": {"type": "float", "nullable": True, "min": 0, "max": 5},
            "ease_of_use": {"type": "float", "nullable": True, "min": 0, "max": 5},
            "features": {"type": "float", "nullable": True, "min": 0, "max": 5},
            "value_for_money": {"type": "float", "nullable": True, "min": 0, "max": 5},
            "customer_service": {"type": "float", "nullable": True, "min": 0, "max": 5},
            "likelihood_to_recommend": {"type": "integer", "nullable": True, "min": 0, "max": 10},
        },
    },
    "review_body": {"type": "string", "nullable": True},
    "pros": {"type": "string", "nullable": True},
    "cons": {"type": "string", "nullable": True},
}


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_category_scraping():
    category_data = await capterra.scrape_category(
        category="scheduling-software",
        max_pages=2,
    )
    validator = Validator(category_product_schema, allow_unknown=True)
    for item in category_data["products"]:
        validate_or_fail(item, validator)
    assert len(category_data["products"]) >= 10
    # the category's page count changes with the site's listings (21 pages until 2026-11-28, 20 since);
    # 10 still tells the last page link apart from the next page link (2)
    if category_data["total_pages"] < 10:
        pytest.fail(
            f"expected total_pages >= 10, got {category_data['total_pages']}"
        )


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_review_scraping():
    reviews_data = await capterra.scrape_reviews(
        url="https://www.capterra.com/p/211559/Trello/reviews/",
        max_review_pages=2,
    )
    validator = Validator(review_schema, allow_unknown=True)
    for item in reviews_data["reviews"]:
        validate_or_fail(item, validator)
    assert len(reviews_data["reviews"]) >= 5
    if reviews_data["total_pages"] != 100:
        pytest.fail(
            f"expected total_pages=100, got {reviews_data['total_pages']}"
        )

