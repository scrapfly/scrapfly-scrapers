import pytest
from cerberus import Validator

import dhl

# every key must be present ("required"): without it an empty result ({}) passed the validation
tracking_event_schema = {
    "timestamp": {"type": "string", "required": True, "minlength": 1},
    "status": {"type": "string", "required": True, "nullable": True},
    "description": {"type": "string", "required": True, "minlength": 1},
    "location": {"type": "string", "required": True, "nullable": True},
}

tracking_result_schema = {
    "classification": {"type": "string", "required": True, "allowed": ["success"]},
    "tracking_number": {"type": "string", "required": True, "minlength": 1},
    "status": {"type": "string", "required": True, "nullable": True},
    "events": {
        "type": "list",
        "required": True,
        "minlength": 1,
        "schema": {"type": "dict", "schema": tracking_event_schema},
    },
    "estimated_delivery": {"type": "string", "required": True, "nullable": True},
    "origin": {"type": "string", "required": True, "nullable": True},
    "destination": {"type": "string", "required": True, "nullable": True},
}


def _validate_or_raise(item, schema):
    validator = Validator(schema, allow_unknown=True)
    if not validator.validate(item):
        raise Exception({"item": item, "errors": validator.errors})


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_scrape_tracking():
    result = await dhl.scrape_tracking("LBAA19526")
    _validate_or_raise(result, tracking_result_schema)
    assert result["tracking_number"] == "LBAA19526"
    assert len(result["events"]) >= 1

