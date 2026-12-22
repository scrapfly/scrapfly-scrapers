from cerberus import Validator
import pytest
import walmart
import pprint

pp = pprint.PrettyPrinter(indent=4)

# enable scrapfly cache
walmart.BASE_CONFIG["cache"] = True


@pytest.fixture(autouse=True)
def fresh_pages_on_rerun(request):
    """a cached page is replayed for 24 hours, so a rerun fetches fresh pages and replaces the cached ones"""
    # pytest-rerunfailures counts the tries in execution_count: 1 on the first try, 2 and up on reruns
    walmart.BASE_CONFIG["cache_clear"] = getattr(request.node, "execution_count", 1) > 1


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}")


product_schema = {
    "product": {
        "type": "dict",
        "schema": {
            "availabilityStatus": {"type": "string"},
            "averageRating": {"type": "float", "min": 0, "max": 5},
            "brand": {"type": "string"},
            "shortDescription": {"type": "string"},
            "id": {"type": "string"},
            "name": {"type": "string"},
            "orderLimit": {"type": "integer"},
            "type": {"type": "string"},
        },
    },
    "reviews": {
        "type": "dict",
        "schema": {
            "averageOverallRating": {"type": "float", "min": 0, "max": 5},
            "customerReviews": {
                "type": "list",
                "schema": {
                    "type": "dict",
                    "schema": {
                        "reviewId": {"type": "string"},
                        "rating": {"type": "float", "min": 0, "max": 5},
                        "reviewSubmissionTime": {"type": "string"},
                        "reviewText": {"type": "string"},
                        "reviewTitle": {"type": "string", "nullable": True},
                    },
                },
            },
        },
    },
}

search_schema = {
    "id": {"type": "string", "nullable": True},
    "usItemId": {"type": "string", "nullable": True},
    "name": {"type": "string", "nullable": True},
    "type": {"type": "string", "nullable": True},
    "imageInfo": {
        "type": "dict",
        "schema": {
            "id": {"type": "string", "nullable": True},
            "name": {"type": "string", "nullable": True},
            "thumbnailUrl": {"type": "string", "nullable": True},
            "size": {"type": "string", "nullable": True},
        },
    },
    "canonicalUrl": {"type": "string", "nullable": True},
    "classType": {"type": "string", "nullable": True},
    "averageRating": {"type": "float", "nullable": True, "min": 0, "max": 5},
    "numberOfReviews": {"type": "integer", "nullable": True, "min": 0},
    "salesUnitType": {"type": "string", "nullable": True},
    "sellerId": {"type": "string", "nullable": True},
    "sellerName": {"type": "string", "nullable": True},
}


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_product_scraping():
    products_data = await walmart.scrape_products(
        urls=[
            "https://www.walmart.com/ip/1736740710",
            "https://www.walmart.com/ip/715596133",
        ]
    )
    validator = Validator(product_schema, allow_unknown=True)
    for item in products_data:
        validate_or_fail(item, validator)
    assert len(products_data) >= 1


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_search_scraping():
    search_data = await walmart.scrape_search(query="laptop", sort="best_seller", max_pages=3)
    validator = Validator(search_schema, allow_unknown=True)
    for item in search_data:
        validate_or_fail(item, validator)
    assert len(search_data) >= 40
