from cerberus import Validator
import pytest

import instagram
import pprint

pp = pprint.PrettyPrinter(indent=2)

# enable cache?
instagram.BASE_CONFIG["cache"] = False


def validate_or_fail(item, validator):
    if not validator.validate(item):
        pp.pformat(item)
        pytest.fail(f"Validation failed for item: {pp.pformat(item)}\nErrors: {validator.errors}")


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=120)
async def test_user_scraping():
    result = await instagram.scrape_user("google")
    schema = {
        "name": {"type": "string"},
        "username": {"type": "string"},
        "id": {"type": "string"},
        "bio": {"type": "string"},
        "followers": {"type": "integer", "min": 0},
        "follows": {"type": "integer", "min": 0},
        "is_private": {"type": "boolean"},
        "is_verified": {"type": "boolean"},
        "is_memorialized": {"type": "boolean"},
        "pronouns": {"type": "list", "nullable": True},
        "account_badges": {"type": "list", "nullable": True},
        "threads_handle": {"type": "string", "nullable": True},
        "profile_image": {"type": "string"},
        "highlights": {
            "type": "list",
            "schema": {
                "type": "dict",
                "schema": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "cover_image": {"type": "string"},
                },
            },
        },
    }
    validator = Validator(schema, allow_unknown=True)
    validate_or_fail(result, validator)


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_post_scraping():
    result = await instagram.scrape_post("https://www.instagram.com/p/Csthn7EO99u/")
    schema = {
        "id": {"type": "string"},
        "shortcode": {"type": "string"},
        "src": {"type": "string"},
        "src_attached": {"type": "list", "schema": {"type": "string"}},
        "likes": {"type": "integer", "min": 0},
        "taken_at": {"type": "integer"},
        "comments_count": {"type": "integer", "min": 0},
        "captions": {"type": "list", "schema": {"type": "string"}},
        "comments": {
            "type": "list",
            "schema": {
                "type": "dict",
                "schema": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                    "owner": {"type": "string"},
                    "created_at": {"type": "integer"},
                },
            },
        },
    }
    validator = Validator(schema, allow_unknown=True)
    validate_or_fail(result, validator)


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=120)
async def test_user_post_scraping():
    schema = {
        "id": {"type": "string"},
        "shortcode": {"type": "string"},
        "url": {"type": "string"},
        "media_type": {"type": "integer"},
        "product_type": {"type": "string"},
        "caption": {"type": "string", "nullable": True},
        "src": {"type": "string"},
        "owner": {"type": "string"},
        "owner_id": {"type": "string"},
        "carousel_media_count": {"type": "integer", "nullable": True, "min": 0},
    }

    posts_all = []
    async for post in instagram.scrape_user_posts("google", max_pages=2):
        posts_all.append(post)
    
    for post in posts_all:
        validator = Validator(schema, allow_unknown=True)
        validate_or_fail(post, validator)

    assert len(posts_all) > 12


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_post_comments_scraping():
    result = await instagram.scrape_post_comments("https://www.instagram.com/p/Csthn7EO99u/")
    schema = {
        "id": {"type": "string"},
        "text": {"type": "string"},
        "created_at": {"type": "integer"},
        "owner": {"type": "string"},
        "owner_id": {"type": "string"},
        "owner_verified": {"type": "boolean"},
        "likes": {"type": "integer", "min": 0},
    }
    assert len(result) > 30
    validator = Validator(schema, allow_unknown=True)
    for comment in result:
        validate_or_fail(comment, validator)
    