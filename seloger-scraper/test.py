from cerberus import Validator
import seloger
import pytest
import pprint

pp = pprint.PrettyPrinter(indent=4)

# enable cache
seloger.BASE_CONFIG["cache"] = True


@pytest.fixture(autouse=True)
def fresh_pages_on_rerun(request):
    """a cached page is replayed for 24 hours, so a rerun fetches fresh pages and replaces the cached ones"""
    # pytest-rerunfailures counts the tries in execution_count: 1 on the first try, 2 and up on reruns
    seloger.BASE_CONFIG["cache_clear"] = getattr(request.node, "execution_count", 1) > 1


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}")


property_schema = {
    "brand": {"type": "string"},
    "sections": {
        "type": "dict",
        "schema": {
            "location": {
                "type": "dict",
                "schema": {
                    "address": {
                        "nullable": True,
                        "type": "dict",
                        "schema": {
                            "country": {"type": "string"},
                            "city": {"type": "string"},
                            "zipCode": {"type": "string"},
                            "district": {"type": "string", "nullable": True},
                        },
                    },
                    "isAddressPublished": {"type": "boolean"},
                    "geometry": {
                        "type": "dict",
                        "schema": {
                            "type": {"type": "string"},
                            "coordinates": {"type": "list"},
                        },
                    },
                },
            },
            "description": {
                "type": "dict",
                "schema": {
                    "description": {"type": "string"},
                    "texts": {
                        "type": "list",
                        "schema": {
                            "type": "dict",
                            "schema": {
                                "text": {"type": "string"},
                            },
                        },
                    },
                    "headline": {"type": "string"},
                },
            },
            "hardFacts": {"type": "dict"},
            "price": {"type": "dict"},
            "features": {
                "type": "dict",
                "schema": {
                    "preview": {
                        "type": "list",
                        "schema": {
                            "type": "dict",
                            "schema": {
                                "icon": {"type": "string"},
                                "value": {"type": "string"},
                            },
                        },
                    },
                    "details": {
                        "type": "dict",
                        "nullable": True
                    },
                },
            },
            "gallery": {
                "type": "dict",
                "schema": {
                    "images": {
                        "type": "list",
                        "schema": {
                            "type": "dict",
                            "schema": {
                                "key": {"type": "string"},
                                "url": {"type": "string"},
                                "alt": {"type": "string", "required": False},
                            },
                        },
                    }
                },
            },
        },
    },
    "contactSections": {
        "nullable": True,
        "type": "dict",
        "schema": {
            "id": {"type": "string"},
            "static": {
                "type": "dict",
                "schema": {
                    "phoneNumbers": {"type": "list", "schema": {"type": "string"}},
                },
            },
            "contactCard": {
                "type": "dict",
                "schema": {
                    "title": {"type": "string"},
                    "subtitle": {"type": "string"},
                    "phoneNumbers": {"type": "list", "schema": {"type": "string"}},
                },
            },
        },
    },
}
search_schema = {
    "title": {"type": "string"},
    "url": {"type": "string"},
    "images": {"type": "list", "schema": {"type": "string"}},
    "price": {"type": "string"},
    "price_per_m2": {"type": "string"},
    "property_facts": {"type": "list", "schema": {"type": "string"}},
    "address": {"type": "string"},
    "agency": {"type": "string", "nullable": True},
}


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_search_scraping():
    search_data = await seloger.scrape_search(
        url="https://www.seloger.com/classified-search?distributionTypes=Buy&estateTypes=Apartment&locations=AD08FR13100",
        max_pages=3,
    )
    validator = Validator(search_schema, allow_unknown=True)
    for item in search_data:
        validate_or_fail(item, validator)
    assert len(search_data) >= 2


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_property_scraping():
    property_data = await seloger.scrape_property(
        urls=[
            "https://www.seloger.com/annonces/achat/appartement/bordeaux-33/193612259.htm",
            "https://www.seloger.com/annonce/achat/nouvelle-aquitaine/gironde-33/bordeaux-33000/267XYAI8HI5K",
            "https://www.seloger.com/annonce/achat/nouvelle-aquitaine/gironde-33/bordeaux-33000/2678R57E48KZ"
        ]
    )
    validator = Validator(property_schema, allow_unknown=True, require_all=False)
    for property in property_data:
        validate_or_fail(property, validator)
    assert len(property_data) >= 1
