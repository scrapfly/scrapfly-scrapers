from cerberus import Validator
import pytest
import wellfound
import pprint

pp = pprint.PrettyPrinter(indent=4)

# enable scrapfly cache
wellfound.BASE_CONFIG["cache"] = True


@pytest.fixture(autouse=True)
def fresh_pages_on_rerun(request):
    """a cached page is replayed for 24 hours, so a rerun fetches fresh pages and replaces the cached ones"""
    # pytest-rerunfailures counts the tries in execution_count: 1 on the first try, 2 and up on reruns
    wellfound.BASE_CONFIG["cache_clear"] = getattr(request.node, "execution_count", 1) > 1


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}")


def require_min_presence(items, key, min_perc=0.1):
    """check whether dataset contains items with some amount of non-null values for a given key"""
    count = sum(1 for item in items if item.get(key))
    if count < len(items) * min_perc:
        pytest.fail(
            f'inadequate presence of "{key}" field in dataset, only {count} out of {len(items)} items have it (expected {min_perc*100}%)'
        )


company_schema = {
    "__typename": {"type": "string"},
    "id": {"type": "string"},
    "name": {"type": "string"},
    "slug": {"type": "string"},
    "jobListingCounts": {
        "type": "dict",
        "schema": {
            "__typename": {"type": "string"},
            "roles": {
                "type": "list",
                "schema": {
                    "type": "dict",
                    "schema": {
                        "__typename": {"type": "string"},
                        "optionId": {"type": "string"},
                        "name": {"type": "string"},
                        "count": {"type": "integer", "min": 0},
                    }
                }
            },
            "locations": {
                "type": "list",
                "schema": {
                    "type": "dict",
                    "schema": {
                        "__typename": {"type": "string"},
                        "optionId": {"type": "string"},
                        "name": {"type": "string"},
                        "count": {"type": "integer", "min": 0},
                    }
                }
            }
        }
    }
}

search_schema = {
    "__typename": {"type": "string"},
    "id": {"type": "string"},
    "companySize": {"type": "string", "nullable": True},
    "highConcept": {"type": "string", "nullable": True},
    "logoUrl": {"type": "string"},
    "name": {"type": "string"},
    "slug": {"type": "string"},
}


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_company_scraping():
    companies_data = await wellfound.scrape_companies(
        urls = [
            "https://www.wellfound.com/company/moxion-power-co/jobs"
        ]
    )
    validator = Validator(company_schema, allow_unknown=True)
    for item in companies_data:
        validate_or_fail(item, validator)
    assert len(companies_data) == 1


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_search_scraping():
    search_data = await wellfound.scrape_search(
        role="python-developer", max_pages=2        
    )
    validator = Validator(search_schema, allow_unknown=True)
    for item in search_data:
        validate_or_fail(item, validator)
    for k in search_schema:
        require_min_presence(search_data, k, min_perc=search_schema[k].get("min_presence", 0.1))
    assert len(search_data) >= 10