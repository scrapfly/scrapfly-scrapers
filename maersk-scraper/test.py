from datetime import datetime, timedelta

import pytest
from cerberus import Validator

import maersk


DEPARTURE_DATE = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")

# every key must be present ("required"): without it an empty result ({}) passed the validation,
# and the lists need at least one item ("minlength"): a result without containers or routes passed too
vessel_schema = {
    "name": {"type": "string", "required": True, "minlength": 1},
    "code": {"type": "string", "required": True},
    "flag_country": {"type": "string", "required": True},
}

port_call_schema = {
    "facility_code": {"type": "string", "required": True, "minlength": 1},
    "geo_id": {"type": "string", "required": True, "nullable": True},
    "estimated_arrival": {"type": "string", "required": True, "nullable": True},
    "estimated_departure": {"type": "string", "required": True, "nullable": True},
    "voyage_number": {"type": "string", "required": True, "nullable": True},
    "service_name": {"type": "string", "required": True, "nullable": True},
    "service_code": {"type": "string", "required": True, "nullable": True},
}

routing_leg_schema = {
    "carriage_type": {"type": "string", "required": True, "minlength": 1},
    "transport_mode": {"type": "string", "required": True, "minlength": 1},
    "vessel": {"type": "dict", "required": True, "nullable": True, "schema": vessel_schema},
    "origin": {"type": "dict", "required": True, "schema": port_call_schema},
    "destination": {"type": "dict", "required": True, "schema": port_call_schema},
    "transit_time": {"type": "string", "required": True, "nullable": True},
}

schedule_route_schema = {
    "route_id": {"type": "string", "required": True, "minlength": 1},
    "route_code": {"type": "string", "required": True, "minlength": 1},
    "route_direction": {"type": "string", "required": True},
    "estimated_transit_time": {"type": "string", "required": True},
    "estimated_transit_days": {"type": "integer", "required": True, "nullable": True},
    "vessel_name": {"type": "string", "required": True, "nullable": True},
    "origin_facility": {"type": "string", "required": True, "nullable": True},
    "destination_facility": {"type": "string", "required": True, "nullable": True},
    "departure_time": {"type": "string", "required": True, "nullable": True},
    "arrival_time": {"type": "string", "required": True, "nullable": True},
    "service_name": {"type": "string", "required": True, "nullable": True},
    "voyage_number": {"type": "string", "required": True, "nullable": True},
    "legs": {
        "type": "list",
        "required": True,
        "minlength": 1,
        "schema": {"type": "dict", "schema": routing_leg_schema},
    },
}

schedule_search_schema = {
    "url": {"type": "string", "required": True, "minlength": 1},
    "from_rkst_code": {"type": "string", "required": True, "minlength": 1},
    "to_rkst_code": {"type": "string", "required": True, "minlength": 1},
    "departure_date": {"type": "string", "required": True, "regex": r"\d{4}-\d{2}-\d{2}"},
    "route_count": {"type": "integer", "required": True, "min": 1},
    "routes": {
        "type": "list",
        "required": True,
        "minlength": 1,
        "schema": {"type": "dict", "schema": schedule_route_schema},
    },
}

tracking_event_schema = {
    "location": {"type": "string", "required": True, "nullable": True},
    "facility": {"type": "string", "required": True, "nullable": True},
    "description": {"type": "string", "required": True, "minlength": 1},
    "date": {"type": "string", "required": True, "nullable": True},
    "vessel": {"type": "string", "required": True, "nullable": True},
    "voyage": {"type": "string", "required": True, "nullable": True},
    "is_current": {"type": "boolean", "required": True},
}

tracking_container_schema = {
    "container_number": {"type": "string", "required": True, "minlength": 1},
    "container_type": {"type": "string", "required": True, "nullable": True},
    "last_updated": {"type": "string", "required": True, "nullable": True},
    "status": {"type": "string", "required": True, "nullable": True},
    "current_location": {"type": "string", "required": True, "nullable": True},
    "status_date": {"type": "string", "required": True, "nullable": True},
    "events": {
        "type": "list",
        "required": True,
        "minlength": 1,
        "schema": {"type": "dict", "schema": tracking_event_schema},
    },
}

tracking_result_schema = {
    "tracking_number": {"type": "string", "required": True, "minlength": 1},
    "origin": {"type": "string", "required": True, "nullable": True},
    "destination": {"type": "string", "required": True, "nullable": True},
    "containers": {
        "type": "list",
        "required": True,
        "minlength": 1,
        "schema": {"type": "dict", "schema": tracking_container_schema},
    },
}


def _validate_or_raise(item, schema):
    validator = Validator(schema, allow_unknown=True)
    if not validator.validate(item):
        raise Exception({"item": item, "errors": validator.errors})


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_scrape_tracking():
    result = await maersk.scrape_tracking("269124324")
    _validate_or_raise(result, tracking_result_schema)
    assert result["tracking_number"] == "269124324"
    assert len(result["containers"]) >= 1


@pytest.mark.asyncio
@pytest.mark.flaky(reruns=3, reruns_delay=30)
async def test_scrape_schedule_search():
    result = await maersk.scrape_schedule_search(
        from_location="2IW9P6J7XAW72",
        to_location="1JUKNJGWHQBNJ",
        from_rkst_code="CNSGH",
        to_rkst_code="NLROT",
        departure_date=DEPARTURE_DATE,
    )
    _validate_or_raise(result, schedule_search_schema)
    assert result["route_count"] == len(result["routes"]) >= 1

