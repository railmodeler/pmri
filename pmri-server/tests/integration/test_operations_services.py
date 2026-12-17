"""Integration tests for the Operations Pro CRUD services."""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from pmri_core.persistence.profile import Profile

from pmri_server.operations_store import OperationsStore


def _wire_store(handle, tmp_path: pathlib.Path) -> pathlib.Path:
    profile = Profile(root=tmp_path, name="dev")
    profile.ensure()
    handle.ctx._operations_store = OperationsStore(profile=profile)
    return profile.operations_dir


def _post(tc: TestClient, topic: str, *, method: str,
          data: dict | None = None) -> dict:
    body: dict = {"type": topic, "method": method}
    if data is not None:
        body["data"] = data
    r = tc.post("/json/", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_cars_put_then_list(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP", "roadNumber": "4449",
            "type": "boxcar", "length": "40",
        })
        _post(tc, "operations-cars", method="put", data={
            "id": "c2", "roadName": "UP", "roadNumber": "844",
        })
        r = _post(tc, "operations-cars", method="list")
    cars = r["data"]
    assert len(cars) == 2
    assert {c["id"] for c in cars} == {"c1", "c2"}
    sp = next(c for c in cars if c["id"] == "c1")
    assert sp["roadName"] == "SP"
    assert sp["type"] == "boxcar"


def test_cars_get_404_on_missing(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-cars", "method": "get",
            "data": {"id": "nope"},
        })
    assert r.status_code == 404


def test_cars_delete_round_trip(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-cars", method="put", data={"id": "c1"})
        r = _post(tc, "operations-cars", method="delete", data={"id": "c1"})
        assert r["data"]["deleted"] is True
        r = _post(tc, "operations-cars", method="list")
    assert r["data"] == []


def test_engines_crud(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-engines", method="put", data={
            "id": "eng-1", "roadName": "SP", "model": "FEF-3",
        })
        r = _post(tc, "operations-engines", method="get", data={"id": "eng-1"})
    assert r["data"]["model"] == "FEF-3"
    assert r["data"]["roadName"] == "SP"


def test_locations_crud(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-locations", method="put", data={
            "id": "loc-1", "name": "Oakland Yard",
        })
        r = _post(tc, "operations-locations", method="list")
    locs = r["data"]
    assert len(locs) == 1
    assert locs[0]["name"] == "Oakland Yard"


def test_unmodeled_fields_round_trip_via_extras(
    tmp_path: pathlib.Path, handle,
) -> None:
    """Keys the Pydantic model doesn't recognise (e.g. ``weightTons``)
    should land in ``extra`` on parse and appear again on list output."""
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP",
            "weightTons": "35.5", "color": "boxcar red",
        })
        r = _post(tc, "operations-cars", method="get", data={"id": "c1"})
    assert r["data"]["weightTons"] == "35.5"
    assert r["data"]["color"] == "boxcar red"


def test_routes_crud_with_stops(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = _post(tc, "operations-routes", method="put", data={
            "id": "r-1", "name": "Local Line", "comment": "weekday",
            "stops": [
                {"stationId": "stn-a", "name": "Oakland",
                 "pickups": "yes", "drops": "yes"},
                {"stationId": "stn-b", "name": "Fremont",
                 "pickups": "yes", "drops": "no"},
            ],
        })
        route = r["data"]
        assert route["name"] == "Local Line"
        assert [s["stationId"] for s in route["stops"]] == [
            "stn-a", "stn-b",
        ]
        assert [s["sequenceId"] for s in route["stops"]] == ["1", "2"]
        r = _post(tc, "operations-routes", method="list")
        assert len(r["data"]) == 1
        _post(tc, "operations-routes", method="put", data={
            "id": "r-1", "name": "Local Line",
            "stops": [{"stationId": "stn-c"}],
        })
        r = _post(tc, "operations-routes", method="get", data={"id": "r-1"})
        assert [s["stationId"] for s in r["data"]["stops"]] == ["stn-c"]


def test_route_delete_round_trip(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-routes", method="put", data={"id": "r-1"})
        r = _post(tc, "operations-routes", method="delete", data={"id": "r-1"})
        assert r["data"]["deleted"] is True
        r = _post(tc, "operations-routes", method="list")
    assert r["data"] == []


def test_trains_crud(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-trains", method="put", data={
            "id": "t-1", "name": "Local 101",
            "route": "r-1",
            "departHour": "09", "departMinute": "30",
        })
        r = _post(tc, "operations-trains", method="get", data={"id": "t-1"})
    train = r["data"]
    assert train["name"] == "Local 101"
    assert train["route"] == "r-1"
    assert train["departHour"] == "09"
    assert train["departMinute"] == "30"


def test_car_persists_through_restart(
    tmp_path: pathlib.Path, handle,
) -> None:
    """Writes land on disk; a fresh OperationsStore reads them back."""
    ops_dir = _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP",
        })
    assert (ops_dir / "OperationsCarRoster.xml").is_file()
    # Instantiate a fresh store over the same profile; the car survives.
    profile = Profile(root=tmp_path, name="dev")
    fresh = OperationsStore(profile=profile)
    cars = list(fresh.cars())
    assert len(cars) == 1
    assert cars[0].id == "c1"
    assert cars[0].road_name == "SP"


def test_commodities_crud(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-commodities", method="put", data={
            "id": "lumber", "name": "Lumber", "priority": "2",
            "description": "rough-sawn",
            "compatibleCarTypes": ["Flat", "Gondola"],
        })
        r = _post(
            tc, "operations-commodities", method="get",
            data={"id": "lumber"},
        )
    data = r["data"]
    assert data["name"] == "Lumber"
    assert data["priority"] == "2"
    assert data["compatibleCarTypes"] == ["Flat", "Gondola"]


def test_commodities_rejects_bad_priority(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-commodities", "method": "put",
            "data": {"id": "c1", "priority": "9"},
        })
    assert r.status_code == 400
    assert "priority" in r.text.lower()


def test_commodities_accepts_comma_string_car_types(
    tmp_path: pathlib.Path, handle,
) -> None:
    """Form posts coalesce the multi-value field to a comma string; the
    service parses either shape."""
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-commodities", method="put", data={
            "id": "c1", "compatibleCarTypes": "Flat, Gondola, Hopper",
        })
        r = _post(
            tc, "operations-commodities", method="get", data={"id": "c1"},
        )
    assert r["data"]["compatibleCarTypes"] == ["Flat", "Gondola", "Hopper"]


def test_operations_config_defaults_when_missing(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = _post(tc, "operations-config", method="get")
    data = r["data"]
    assert data["cabooseEraCutoffYear"] == "1982"
    assert data["extraNameAffixMode"] == "prefix"
    assert data["extraPlaceholderDepartureTime"] == "06:00"


def test_operations_config_put_round_trip(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-config", method="put", data={
            "operatingDate": "2026-12-13",
            "defaultMaxTrainLength": "40",
            "defaultMinTrainLength": "8",
            "extraNameAffixMode": "suffix",
            "extraPlaceholderDepartureTime": "07:00",
        })
        r = _post(tc, "operations-config", method="get")
    data = r["data"]
    assert data["operatingDate"] == "2026-12-13"
    assert data["defaultMaxTrainLength"] == "40"
    assert data["extraNameAffixMode"] == "suffix"


def test_operations_config_emits_day_changed_on_date_set(
    tmp_path: pathlib.Path, handle,
) -> None:
    """Setting operatingDate fires ``fast_clock.day_changed`` with the
    parsed date. Phase B subscribers hang off this signal."""
    import datetime as _dt

    from pmri_core.beans.fast_clock import FastClock
    _wire_store(handle, tmp_path)
    clock = FastClock()
    handle.ctx.fast_clock = clock
    received: list[_dt.date] = []
    clock.day_changed.connect(lambda d: received.append(d))
    with TestClient(handle.app) as tc:
        _post(tc, "operations-config", method="put", data={
            "operatingDate": "2026-12-13",
        })
    assert received == [_dt.date(2026, 12, 13)]


def test_operations_config_day_changed_silent_on_same_date(
    tmp_path: pathlib.Path, handle,
) -> None:
    import datetime as _dt

    from pmri_core.beans.fast_clock import FastClock
    _wire_store(handle, tmp_path)
    clock = FastClock()
    handle.ctx.fast_clock = clock
    received: list[_dt.date] = []
    clock.day_changed.connect(lambda d: received.append(d))
    with TestClient(handle.app) as tc:
        _post(tc, "operations-config", method="put", data={
            "operatingDate": "2026-12-13",
        })
        _post(tc, "operations-config", method="put", data={
            "operatingDate": "2026-12-13",   # unchanged
        })
    # Only the first call fires.
    assert received == [_dt.date(2026, 12, 13)]


def test_operations_config_rejects_bad_affix_mode(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-config", "method": "put",
            "data": {"extraNameAffixMode": "middle"},
        })
    assert r.status_code == 400
    assert "affix" in r.text.lower() or "prefix" in r.text.lower()


def test_location_round_trips_commodity_lists(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-locations", method="put", data={
            "id": "mill", "name": "Sawmill",
            "commoditiesOut": ["lumber", "chips"],
            "timeToLoad": "2", "timeToUnload": "0",
        })
        r = _post(
            tc, "operations-locations", method="get", data={"id": "mill"},
        )
    data = r["data"]
    assert data["commoditiesOut"] == ["lumber", "chips"]
    assert data["timeToLoad"] == "2"


def test_location_rejects_zero_times_with_commodities(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-locations", "method": "put",
            "data": {
                "id": "mill", "name": "Sawmill",
                "commoditiesOut": ["lumber"],
                "timeToLoad": "0", "timeToUnload": "0",
            },
        })
    assert r.status_code == 400
    assert "time" in r.text.lower()


def test_car_extended_fields_round_trip(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP",
            "emptyWeightLbs": "35000", "loadedWeightLbs": "140000",
            "homeStation": "oak", "timeAtLocation": "3",
            "allowAnyCommodity": "true",
            "allowedCommodities": ["lumber", "coal"],
        })
        r = _post(
            tc, "operations-cars", method="get", data={"id": "c1"},
        )
    data = r["data"]
    assert data["emptyWeightLbs"] == "35000"
    assert data["loadedWeightLbs"] == "140000"
    assert data["homeStation"] == "oak"
    assert data["timeAtLocation"] == "3"
    assert data["allowAnyCommodity"] == "true"
    assert data["allowedCommodities"] == ["lumber", "coal"]


def test_station_rejects_dropoff_over_siding(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-stations", "method": "put",
            "data": {"id": "s1", "sidingCapacity": "5", "dropOffCapacity": "7"},
        })
    assert r.status_code == 400
    assert "dropoffcapacity" in r.text.lower() or "siding" in r.text.lower()


def test_engine_max_pull_round_trip(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-engines", method="put", data={
            "id": "eng-1", "roadName": "SP", "maxPullWeightTons": "4500",
        })
        r = _post(
            tc, "operations-engines", method="get", data={"id": "eng-1"},
        )
    assert r["data"]["maxPullWeightTons"] == "4500"


def test_train_phase_a_fields_round_trip(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-trains", method="put", data={
            "id": "t-50", "name": "Westbound Local",
            "status": "Ready",
            "actualDepartureTime": "08:15",
            "turnSourceTrainId": "t-51",
            "daysOfWeek": ["M", "W", "F"],
        })
        r = _post(
            tc, "operations-trains", method="get", data={"id": "t-50"},
        )
    data = r["data"]
    assert data["status"] == "Ready"
    assert data["actualDepartureTime"] == "08:15"
    assert data["turnSourceTrainId"] == "t-51"
    assert data["daysOfWeek"] == ["M", "W", "F"]


def test_train_rejects_bad_status(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-trains", "method": "put",
            "data": {"id": "t-1", "status": "InProgress"},
        })
    assert r.status_code == 400
    assert "status" in r.text.lower()


def test_train_rejects_bad_day_of_week(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-trains", "method": "put",
            "data": {"id": "t-1", "daysOfWeek": ["Mon"]},
        })
    assert r.status_code == 400
    assert "daysofweek" in r.text.lower()


# ----- freight waybills ---------------------------------------------------


def _setup_station_and_location(tc: TestClient) -> None:
    _post(tc, "operations-stations", method="put", data={
        "id": "A", "name": "Alpha",
    })
    _post(tc, "operations-stations", method="put", data={
        "id": "C", "name": "Charlie",
    })
    _post(tc, "operations-locations", method="put", data={
        "id": "A-mill", "name": "Mill", "stationId": "A",
    })
    _post(tc, "operations-locations", method="put", data={
        "id": "C-depot", "name": "Depot", "stationId": "C",
    })


def test_freight_waybill_round_trip(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _setup_station_and_location(tc)
        _post(tc, "operations-freight-waybills", method="put", data={
            "id": "wb-1", "fromStation": "A", "toStation": "C",
            "shipper": "A-mill", "consignee": "C-depot",
            "carType": "Boxcar", "commodityId": "lumber",
            "route": ["A", "*", "C"],
        })
        r = _post(
            tc, "operations-freight-waybills", method="get",
            data={"id": "wb-1"},
        )
    data = r["data"]
    assert data["fromStation"] == "A"
    assert data["toStation"] == "C"
    assert data["route"] == ["A", "*", "C"]


def test_freight_waybill_requires_defined_station(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-freight-waybills", "method": "put",
            "data": {
                "id": "wb-1", "fromStation": "Elsewhere",
                "toStation": "Beyond",
            },
        })
    assert r.status_code == 400
    assert "station" in r.text.lower()


def test_freight_waybill_route_endpoint_mismatch(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _setup_station_and_location(tc)
        r = tc.post("/json/", json={
            "type": "operations-freight-waybills", "method": "put",
            "data": {
                "id": "wb-1", "fromStation": "A", "toStation": "C",
                "route": ["A", "*", "B"],   # last != toStation
            },
        })
    assert r.status_code == 400
    assert "route" in r.text.lower()


def test_freight_waybill_pipe_route_parses(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _setup_station_and_location(tc)
        _post(tc, "operations-freight-waybills", method="put", data={
            "id": "wb-1", "fromStation": "A", "toStation": "C",
            "route": "A|*|C",
        })
        r = _post(
            tc, "operations-freight-waybills", method="get",
            data={"id": "wb-1"},
        )
    assert r["data"]["route"] == ["A", "*", "C"]


def test_empty_car_bill_rejects_second_for_loading(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-empty-car-bills", method="put", data={
            "id": "shipping", "kind": "ForLoading",
        })
        r = tc.post("/json/", json={
            "type": "operations-empty-car-bills", "method": "put",
            "data": {"id": "shipping-2", "kind": "ForLoading"},
        })
    assert r.status_code == 400
    assert "forloading" in r.text.lower()


def test_empty_car_bill_for_home_needs_yard(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-stations", method="put", data={
            "id": "A", "name": "Alpha", "sidingCapacity": "10",
        })
        # No yard location and no drop-off capacity → error.
        r = tc.post("/json/", json={
            "type": "operations-empty-car-bills", "method": "put",
            "data": {"id": "home-A", "kind": "ForHome", "stationId": "A"},
        })
    assert r.status_code == 400
    assert "yard" in r.text.lower() or "dropoff" in r.text.lower()


def test_commodity_name_must_be_unique(
    tmp_path: pathlib.Path, handle,
) -> None:
    """Different ids with the same name are rejected; a qualifier makes
    it OK ('Lumber' + 'Cut Lumber')."""
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-commodities", method="put", data={
            "id": "lumber", "name": "Lumber", "priority": "2",
        })
        r = tc.post("/json/", json={
            "type": "operations-commodities", "method": "put",
            "data": {"id": "lumber-2", "name": "lumber"},
        })
        assert r.status_code == 400
        assert "already exists" in r.text.lower()
        # Qualifier allowed.
        _post(tc, "operations-commodities", method="put", data={
            "id": "cut-lumber", "name": "Cut Lumber",
        })
        # Editing the same row keeps the name.
        _post(tc, "operations-commodities", method="put", data={
            "id": "lumber", "name": "Lumber", "priority": "1",
        })


def test_freight_waybill_free_text_shipper_when_no_spurs(
    tmp_path: pathlib.Path, handle,
) -> None:
    """If the from-station has no Spur locations, shipper may be
    free text (station only has a yard / staging)."""
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-stations", method="put", data={
            "id": "Y", "name": "Yards",
        })
        _post(tc, "operations-stations", method="put", data={
            "id": "C", "name": "Charlie",
        })
        _post(tc, "operations-locations", method="put", data={
            "id": "Y-yard", "name": "Classification",
            "stationId": "Y", "kind": "yard",
        })
        _post(tc, "operations-locations", method="put", data={
            "id": "C-depot", "name": "Depot",
            "stationId": "C", "kind": "spur",
        })
        # Y has no Spur locations -- shipper falls back to free text.
        _post(tc, "operations-freight-waybills", method="put", data={
            "id": "wb-ft", "fromStation": "Y", "toStation": "C",
            "shipper": "Acme Industries",
            "consignee": "C-depot",
        })


def test_freight_waybill_shipper_must_be_spur_when_spurs_exist(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-stations", method="put", data={
            "id": "A", "name": "Alpha",
        })
        _post(tc, "operations-stations", method="put", data={
            "id": "C", "name": "Charlie",
        })
        _post(tc, "operations-locations", method="put", data={
            "id": "A-mill", "name": "Mill",
            "stationId": "A", "kind": "spur",
        })
        _post(tc, "operations-locations", method="put", data={
            "id": "C-depot", "name": "Depot",
            "stationId": "C", "kind": "spur",
        })
        # Free-text shipper rejected when A has a Spur ("A-mill").
        r = tc.post("/json/", json={
            "type": "operations-freight-waybills", "method": "put",
            "data": {
                "id": "wb-1", "fromStation": "A", "toStation": "C",
                "shipper": "Acme Industries",
                "consignee": "C-depot",
            },
        })
        assert r.status_code == 400
        assert "spur" in r.text.lower()


def test_empty_car_bill_for_home_passes_with_yard(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-stations", method="put", data={
            "id": "A", "name": "Alpha",
        })
        _post(tc, "operations-locations", method="put", data={
            "id": "A-yard", "name": "Alpha Yard",
            "stationId": "A", "kind": "yard",
        })
        _post(tc, "operations-empty-car-bills", method="put", data={
            "id": "home-A", "kind": "ForHome", "stationId": "A",
        })
        r = _post(
            tc, "operations-empty-car-bills", method="list",
        )
    assert any(t["id"] == "home-A" for t in r["data"])
