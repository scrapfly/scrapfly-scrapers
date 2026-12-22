import json
import os
from pathlib import Path
from cerberus import Validator
import pytest

import ebay
import pprint
import datetime

pp = pprint.PrettyPrinter(indent=4)

# disable cache
ebay.BASE_CONFIG["cache"] = False


class DateTimeValidator(Validator):
    def _validate_min_presence(self, min_presence, field, value):
        """{'type': 'float'}"""
        pass  # required for adding non-standard keys to schema

    def _validate_type_datetime(self, value):
        """Enables validation for `datetime.datetime` data type."""

        if not isinstance(value, datetime.datetime):
            self._error("value must be a datetime object")


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(f"Validation failed for item: {item}\nErrors: {validator.errors}")


def require_min_presence(items, key, min_perc=0.1):
    """check whether dataset contains items with some amount of non-null values for a given key"""
    count = sum(1 for item in items if item.get(key))
    if count < len(items) * min_perc:
        pytest.fail(
            f'inadequate presence of "{key}" field in dataset, only {count} out of {len(items)} items have it (expected {min_perc*100}%)'
        )

@pytest.mark.flaky(reruns=3, reruns_delay=30)
@pytest.mark.asyncio
async def test_product_scraping():
    result = await ebay.scrape_product("https://www.ebay.com/itm/225505602327")
    schema = {
        "url": {"type": "string"},
        "id": {"type": "string", "regex": r"\d+"},
        "name": {"type": "string", "minlength": 1},
        "price": {"type": "string", "minlength": 1},
        "seller_name": {"type": "string", "minlength": 1},
        "seller_url": {"type": "string", },
        "photos": {"type": "list", "schema": {"type": "string", "regex": r"https://.+"}},
        "description_url": {"type": "string", "regex": r"https://.+?ebaydesc\.com/.+"},
        "features": {"type": "dict"},
    }
    validator = Validator(schema, allow_unknown=True)
    validate_or_fail(result, validator)
    assert result["features"]
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        (Path(__file__).parent / 'results/product.json').write_text(json.dumps(result, indent=2, ensure_ascii=False))


@pytest.mark.flaky(reruns=3, reruns_delay=30)
@pytest.mark.asyncio
async def test_product_variants_scraping():
    variants = await ebay.scrape_product_variants("https://www.ebay.com/itm/225505602327")
    variant_schema = {
        "id": {"type": "string", "regex": r"\d+", "minlength": 1},
        "price_original": {"type": "number"},
        "price_original_currency": {"type": "string", "minlength": 1},
        "price_converted": {"type": "number"},
        "price_converted_currency": {"type": "string", "minlength": 1},
        "out_of_stock": {"type": "boolean"},
        "quantity_available": {"type": "integer", "nullable": True},
        "images": {"type": "list", "schema": {"type": "string"}, "nullable": True},
        # this item specific
        "Model": {"type": "string", "minlength": 1},
        "Color": {"type": "string", "minlength": 1},
        "Storage Capacity": {"type": "string", "minlength": 1},
    }
    validator = Validator(variant_schema, allow_unknown=True)
    for variant in variants:
        validate_or_fail(variant, validator)
    assert len(variants) > 1
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        (Path(__file__).parent / 'results/product-with-variants.json').write_text(json.dumps(variants, indent=2, ensure_ascii=False))

@pytest.mark.flaky(reruns=3, reruns_delay=30)
@pytest.mark.asyncio
async def test_search_scraping():
    url = "https://www.ebay.com/sch/i.html?_from=R40&_nkw=iphone&_sacat=0&LH_TitleDesc=0&Storage%2520Capacity=16%2520GB&_dcat=9355&_ipg=240&rt=nc&LH_All=1"
    result = await ebay.scrape_search(url, max_pages=3)
    schema = {
        "url": {"type": "string", "regex": r"https://www.ebay.com/itm/\d+"},
        # note: could be placeholder - https://secureir.ebaystatic.com/pictures/aw/pics/stockimage1.jpg
        "photo": {
            "type": "string",
            "regex": r"https://i.ebayimg.com/images/.+?|https://.+ebaystatic.com/.+",
            "nullable": True,
        },
        "title": {"type": "string", "minlength": 1, "nullable": True},
        "location": {"type": "string", "nullable": True, "min_presence": 0.01},
        "subtitles": {"type": "string", "min_presence": 0.01, "nullable": True},
        "shipping": {"type": "string", "nullable": True},
        "rating": {"type": "string", "nullable": True, "nullable": True},
        "rating_count": {"type": "integer", "nullable": True, "min": 0},
        "price": {"type": "string", "nullable": True},
    }
    validator = DateTimeValidator(schema, allow_unknown=True)
    assert len(result) >= 30
    for item in result:
        validate_or_fail(item, validator)
    for k in schema:
        require_min_presence(result, k, min_perc=schema[k].get("min_presence", 0.1))
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        (Path(__file__).parent / 'results/search.json').write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str))
