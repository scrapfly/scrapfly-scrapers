import json
import os
from pathlib import Path
from cerberus import Validator
import pytest

import indeed

# enable cache?
indeed.BASE_CONFIG["cache"] = os.getenv("SCRAPFLY_CACHE") == "true"


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_search_scraping():
    url = "https://www.indeed.com/jobs?q=python&l=Texas"
    result = await indeed.scrape_search(url, max_results=10)

    schema = {
        "jobkey": {"type": "string"},
        "jobLocationCity": {"type": "string"},
        "jobLocationState": {"type": "string"},
        "company": {"type": "string"},
        "companyRating": {"type": "float", "min": 0, "max": 5},
        "companyReviewCount": {"type": "integer", "min": 0},
        "displayTitle": {"type": "string"},
    }
    validator = Validator(schema, allow_unknown=True)
    for item in result:
        if not validator.validate(item):
            raise Exception({"item": item, "errors": validator.errors})
    # after the loop, so an empty result fails the test
    assert len(result) >= 10
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        result.sort(key=lambda x: x["jobkey"])
        (Path(__file__).parent / "results/search.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False, default=str)
        )


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_job_scraping():
    jobs = ["5592dff876a8add4", "d0496cae29ae5e66"]
    result = await indeed.scrape_jobs(jobs)
    assert len(result) == 2
    for r in result:
        schema = {
            "jobTitle": {"type": "string"},
            "subtitle": {"type": "string"},
            "jobType": {"type": "string"},
            "companyName": {"type": "string"},
            "description": {"type": "string", "minlength": 100},
            "companyImagesModel": {
                "type": "dict",
                "schema": {
                    "logoUrl": {"type": "string", "nullable": True},
                },
            },
            "companyReviewModel": {
                "type": "dict",
                "nullable": True,
                "schema": {
                    "desktopCompanyLink": {"type": "string"},
                    "companyName": {"type": "string"},
                    "ratingsModel": {
                        "type": "dict",
                        "schema": {
                            "count": {"type": "integer", "min": 0},
                            "rating": {"type": "float", "min": 0, "max": 5},
                        },
                    },
                },
            },
        }
        validator = Validator(schema, allow_unknown=True)
        if not validator.validate(r):
            raise Exception({"item": r, "errors": validator.errors})
    if os.getenv("SAVE_TEST_RESULTS") == "true":
        result.sort(key=lambda x: x["jobTitle"])
        (Path(__file__).parent / "results/jobs.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False, default=str)
        )
