"""Integration tests for the Phase B day-roll service."""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from pmri_core.persistence.profile import Profile

from pmri_server.operations_store import OperationsStore


def _wire_store(handle, tmp_path: pathlib.Path) -> None:
    profile = Profile(root=tmp_path, name="dev")
    profile.ensure()
    handle.ctx._operations_store = OperationsStore(profile=profile)


def _post(tc: TestClient, topic: str, *, method: str,
          data: dict | None = None) -> dict:
    body: dict = {"type": topic, "method": method}
    if data is not None:
        body["data"] = data
    r = tc.post("/json/", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _seed_minimal(tc: TestClient) -> None:
    """Minimal railroad: 1 shipper station + 1 consignee station,
    1 spur per station, 1 waybill in the library, 1 car at the
    shipper spur."""
    _post(tc, "operations-stations", method="put", data={
        "id": "A", "name": "Alpha",
    })
    _post(tc, "operations-stations", method="put", data={
        "id": "C", "name": "Charlie",
    })
    _post(tc, "operations-locations", method="put", data={
        "id": "A-mill", "name": "Mill",
        "stationId": "A", "kind": "spur",
        "timeToLoad": "2", "timeToUnload": "0",
    })
    _post(tc, "operations-locations", method="put", data={
        "id": "C-depot", "name": "Depot",
        "stationId": "C", "kind": "spur",
        "timeToLoad": "0", "timeToUnload": "1",
    })
    _post(tc, "operations-commodities", method="put", data={
        "id": "lumber", "name": "Lumber", "priority": "2",
    })
    _post(tc, "operations-freight-waybills", method="put", data={
        "id": "wb-lumber", "fromStation": "A", "toStation": "C",
        "shipper": "A-mill", "consignee": "C-depot",
        "carType": "Boxcar", "commodityId": "lumber",
    })
    # Attach the waybill to the mill's new_shipments so the day-roll
    # can pick it. upsert the location with newShipments as a list.
    _post(tc, "operations-locations", method="put", data={
        "id": "A-mill", "name": "Mill",
        "stationId": "A", "kind": "spur",
        "timeToLoad": "2", "timeToUnload": "0",
        "newShipments": ["wb-lumber"],
    })


def test_status_returns_defaults_on_empty_store(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = _post(tc, "operations-day-roll", method="get")
    assert r["data"]["carCount"] == 0
    assert r["data"]["waybillCount"] == 0


def test_advance_bumps_time_at_location(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _seed_minimal(tc)
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP", "type": "Boxcar",
            "load": "E", "locationId": "A-mill",
            "timeAtLocation": "1",
            "allowAnyCommodity": "true",
        })
        _post(tc, "operations-day-roll", method="put", data={
            "action": "advance", "days": 1,
        })
        r = _post(tc, "operations-cars", method="get", data={"id": "c1"})
    # time_at_location was 1; after a 1-day bump but then the E→F
    # transition fires (time 2 > ttl 2? no, 2 <= 2 so no fire).
    assert r["data"]["timeAtLocation"] == "2"
    assert r["data"]["load"] == "E"


def test_advance_fires_e_to_f_when_aged_past_threshold(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _seed_minimal(tc)
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP", "type": "Boxcar",
            "load": "E", "locationId": "A-mill",
            "timeAtLocation": "2",
            "allowAnyCommodity": "true",
        })
        r = _post(tc, "operations-day-roll", method="put", data={
            "action": "advance", "days": 1,
        })
    assert r["data"]["emptyToFull"] == 1
    # Car flipped to F, time reset to 0.
    with TestClient(handle.app) as tc:
        r = _post(tc, "operations-cars", method="get", data={"id": "c1"})
    assert r["data"]["load"] == "F"
    assert r["data"]["timeAtLocation"] == "0"
    # Waybill is bound to the car.
    with TestClient(handle.app) as tc:
        r = _post(
            tc, "operations-freight-waybills", method="get",
            data={"id": "wb-lumber"},
        )
    assert r["data"]["assignedToCarId"] == "c1"
    # And removed from the location's new_shipments queue.
    with TestClient(handle.app) as tc:
        r = _post(
            tc, "operations-locations", method="get",
            data={"id": "A-mill"},
        )
    assert "wb-lumber" not in (r["data"].get("newShipments") or [])


def test_advance_fires_f_to_e_at_consignee(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _seed_minimal(tc)
        # Create a For Home template so the F→E has somewhere to go.
        _post(tc, "operations-locations", method="put", data={
            "id": "A-yard", "name": "Alpha Yard",
            "stationId": "A", "kind": "yard",
        })
        _post(tc, "operations-empty-car-bills", method="put", data={
            "id": "home-A", "kind": "ForHome", "stationId": "A",
        })
        # Bind the waybill to the car (as if it was already delivered).
        _post(tc, "operations-freight-waybills", method="put", data={
            "id": "wb-lumber", "fromStation": "A", "toStation": "C",
            "shipper": "A-mill", "consignee": "C-depot",
            "carType": "Boxcar", "commodityId": "lumber",
            "assignedToCarId": "c1",
        })
        _post(tc, "operations-cars", method="put", data={
            "id": "c1", "roadName": "SP", "type": "Boxcar",
            "load": "F", "locationId": "C-depot",
            "timeAtLocation": "1", "homeStation": "A",
            "allowAnyCommodity": "true",
        })
        r = _post(tc, "operations-day-roll", method="put", data={
            "action": "advance", "days": 1,
        })
    assert r["data"]["fullToEmpty"] == 1
    with TestClient(handle.app) as tc:
        r = _post(tc, "operations-cars", method="get", data={"id": "c1"})
    data = r["data"]
    assert data["load"] == "E"
    assert data["timeAtLocation"] == "0"
    assert data["emptyBillTemplateId"] == "home-A"
    # Waybill released.
    with TestClient(handle.app) as tc:
        r = _post(
            tc, "operations-freight-waybills", method="get",
            data={"id": "wb-lumber"},
        )
    assert r["data"].get("assignedToCarId", "") == ""


def test_advance_updates_operating_date(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-config", method="put", data={
            "operatingDate": "2026-12-14",
        })
        r = _post(tc, "operations-day-roll", method="put", data={
            "action": "advance", "days": 2,
        })
    assert r["data"]["operatingDate"] == "2026-12-16"
    assert r["data"]["daysAdvanced"] == 2
    assert r["data"]["dayOfWeek"] == "W"   # 2026-12-16 is a Wednesday


def test_advance_resets_arrived_scheduled_trains(
    tmp_path: pathlib.Path, handle,
) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        _post(tc, "operations-trains", method="put", data={
            "id": "t-50", "name": "Westbound",
            "status": "Arrived",
            "actualDepartureTime": "08:15",
            "assignedCarIds": ["c1", "c2"],
        })
        r = _post(tc, "operations-day-roll", method="put", data={
            "action": "advance", "days": 1,
        })
    assert r["data"]["trainsReset"] == ["t-50"]
    with TestClient(handle.app) as tc:
        r = _post(tc, "operations-trains", method="get", data={"id": "t-50"})
    data = r["data"]
    assert data["status"] == "Pending"
    # Manifest wiped.
    assert data.get("assignedCarIds") in (None, [], "")
    assert data.get("actualDepartureTime", "") == ""


def test_advance_rejects_zero_days(tmp_path: pathlib.Path, handle) -> None:
    _wire_store(handle, tmp_path)
    with TestClient(handle.app) as tc:
        r = tc.post("/json/", json={
            "type": "operations-day-roll", "method": "put",
            "data": {"action": "advance", "days": 0},
        })
    assert r.status_code == 400


def test_advance_emits_day_changed_when_fast_clock_wired(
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
            "operatingDate": "2026-12-14",
        })
        received.clear()   # ignore the config-set emission
        _post(tc, "operations-day-roll", method="put", data={
            "action": "advance", "days": 1,
        })
    assert received == [_dt.date(2026, 12, 15)]
