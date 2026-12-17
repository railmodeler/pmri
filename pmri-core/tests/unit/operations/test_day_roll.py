"""Unit tests for the Phase B day-roll pure functions."""
from __future__ import annotations

import random

from pmri_core.operations.day_roll import (
    advance_time_at_locations,
    randomize_shipments,
    transition_empty_to_full,
    transition_full_to_empty,
)
from pmri_core.persistence.operations_xml import (
    Car,
    EmptyCarBillTemplate,
    FreightWaybill,
    Location,
)


def _mk_location(**overrides) -> Location:
    # Pydantic alias set on each field -- pass through via wire-shape keys.
    _ALIASES = {
        "station_id": "stationId",
        "time_to_load": "timeToLoad",
        "time_to_unload": "timeToUnload",
        "new_shipments": "newShipments",
        "car_types": "carTypes",
    }
    base = {
        "id": "loc", "name": "Loc", "stationId": "s", "kind": "spur",
        "timeToLoad": "0", "timeToUnload": "0",
    }
    for k, v in overrides.items():
        base[_ALIASES.get(k, k)] = v
    return Location(**base)


def _mk_car(**overrides) -> Car:
    _ALIASES = {
        "location_id": "locationId",
        "time_at_location": "timeAtLocation",
        "allow_any_commodity": "allowAnyCommodity",
        "allowed_commodities": "allowedCommodities",
        "home_station": "homeStation",
    }
    base = {
        "id": "c1", "type": "Boxcar",
        "locationId": "loc", "load": "E",
        "timeAtLocation": "1",
        "allowAnyCommodity": "true",
    }
    for k, v in overrides.items():
        base[_ALIASES.get(k, k)] = v
    return Car(**base)


# ----- aging ---------------------------------------------------------------


def test_aging_bumps_cars_at_commodity_locations() -> None:
    loc = _mk_location(time_to_load="2")
    car = _mk_car(time_at_location="1")
    [out] = advance_time_at_locations([car], [loc])
    assert out.time_at_location == "2"


def test_aging_skips_yards() -> None:
    yard = _mk_location(kind="yard", time_to_load="0", time_to_unload="0")
    car = _mk_car(time_at_location="3")
    [out] = advance_time_at_locations([car], [yard])
    assert out.time_at_location == "3"


def test_aging_bumps_by_delta() -> None:
    loc = _mk_location(time_to_load="2")
    car = _mk_car(time_at_location="1")
    [out] = advance_time_at_locations([car], [loc], days=3)
    assert out.time_at_location == "4"


def test_aging_noop_for_unknown_location() -> None:
    car = _mk_car(location_id="unknown", time_at_location="5")
    [out] = advance_time_at_locations([car], [])
    assert out.time_at_location == "5"


# ----- E -> F --------------------------------------------------------------


def test_e_to_f_loads_car_with_matching_waybill() -> None:
    loc = _mk_location(
        id="mill", time_to_load="2",
        new_shipments=["wb-1"],
    )
    car = _mk_car(load="E", time_at_location="3", location_id="mill")
    wb = FreightWaybill(
        id="wb-1", fromStation="mill", shipper="mill",
        toStation="depot", consignee="depot",
        carType="Boxcar", commodityId="lumber",
    )
    mutation = transition_empty_to_full(car, loc, [wb])
    assert mutation is not None
    assert mutation.car.load == "F"
    assert mutation.car.time_at_location == "0"
    assert mutation.car.empty_bill_template_id == ""
    # Waybill gets bound to this car.
    (bound,) = mutation.waybill_upserts
    assert bound.id == "wb-1"
    assert bound.assigned_to_car_id == "c1"


def test_e_to_f_requires_aging_past_time_to_load() -> None:
    loc = _mk_location(id="mill", time_to_load="3", new_shipments=["wb-1"])
    car = _mk_car(load="E", time_at_location="3", location_id="mill")
    wb = FreightWaybill(id="wb-1", shipper="mill")
    assert transition_empty_to_full(car, loc, [wb]) is None


def test_e_to_f_requires_time_to_load_positive() -> None:
    loc = _mk_location(id="mill", time_to_load="0", new_shipments=["wb-1"])
    car = _mk_car(load="E", time_at_location="5", location_id="mill")
    wb = FreightWaybill(id="wb-1")
    assert transition_empty_to_full(car, loc, [wb]) is None


def test_e_to_f_skips_full_cars() -> None:
    loc = _mk_location(id="mill", time_to_load="2", new_shipments=["wb-1"])
    car = _mk_car(load="F", time_at_location="5", location_id="mill")
    wb = FreightWaybill(id="wb-1")
    assert transition_empty_to_full(car, loc, [wb]) is None


def test_e_to_f_filters_by_car_type() -> None:
    loc = _mk_location(id="mill", time_to_load="2", new_shipments=["wb-1"])
    car = _mk_car(load="E", type="Flatcar", time_at_location="3")
    wb = FreightWaybill(id="wb-1", carType="Boxcar")
    assert transition_empty_to_full(car, loc, [wb]) is None


def test_e_to_f_filters_by_commodity_allowlist() -> None:
    loc = _mk_location(id="mill", time_to_load="2", new_shipments=["wb-1"])
    car = _mk_car(
        load="E", time_at_location="3",
        allow_any_commodity="", allowedCommodities=["coal"],
    )
    wb = FreightWaybill(id="wb-1", commodityId="lumber")
    assert transition_empty_to_full(car, loc, [wb]) is None


def test_e_to_f_skips_already_assigned_waybill() -> None:
    loc = _mk_location(id="mill", time_to_load="2", new_shipments=["wb-1"])
    car = _mk_car(load="E", time_at_location="3")
    wb = FreightWaybill(id="wb-1", assignedToCarId="someone-else")
    assert transition_empty_to_full(car, loc, [wb]) is None


# ----- F -> E --------------------------------------------------------------


def test_f_to_e_unloads_with_for_home_template() -> None:
    loc = _mk_location(id="depot", time_to_unload="1")
    car = _mk_car(
        load="F", time_at_location="2",
        location_id="depot", home_station="",
    )
    wb = FreightWaybill(id="wb-1", assignedToCarId="c1")
    tmpl = EmptyCarBillTemplate(id="home-A", kind="ForHome", stationId="A")
    mut = transition_full_to_empty(car, loc, [wb], [tmpl])
    assert mut is not None
    assert mut.car.load == "E"
    assert mut.car.time_at_location == "0"
    assert mut.car.empty_bill_template_id == "home-A"
    (released,) = mut.waybill_upserts
    assert released.id == "wb-1"
    assert released.assigned_to_car_id == ""


def test_f_to_e_prefers_template_matching_home_station() -> None:
    loc = _mk_location(id="depot", time_to_unload="1")
    car = _mk_car(load="F", time_at_location="2", home_station="A")
    tmpls = [
        EmptyCarBillTemplate(id="home-B", kind="ForHome", stationId="B"),
        EmptyCarBillTemplate(id="home-A", kind="ForHome", stationId="A"),
    ]
    mut = transition_full_to_empty(car, loc, [], tmpls, rng=random.Random(0))
    assert mut is not None
    assert mut.car.empty_bill_template_id == "home-A"


def test_f_to_e_falls_back_to_random_when_home_not_set() -> None:
    loc = _mk_location(id="depot", time_to_unload="1")
    car = _mk_car(load="F", time_at_location="2")
    tmpls = [
        EmptyCarBillTemplate(id="home-A", kind="ForHome", stationId="A"),
    ]
    mut = transition_full_to_empty(
        car, loc, [], tmpls, rng=random.Random(42),
    )
    assert mut is not None
    assert mut.car.empty_bill_template_id == "home-A"


def test_f_to_e_requires_aging_past_time_to_unload() -> None:
    loc = _mk_location(id="depot", time_to_unload="2")
    car = _mk_car(load="F", time_at_location="1")
    tmpl = EmptyCarBillTemplate(id="home-A", kind="ForHome", stationId="A")
    assert transition_full_to_empty(car, loc, [], [tmpl]) is None


def test_f_to_e_skips_empty_cars() -> None:
    loc = _mk_location(id="depot", time_to_unload="1")
    car = _mk_car(load="E", time_at_location="5")
    tmpl = EmptyCarBillTemplate(id="home-A", kind="ForHome", stationId="A")
    assert transition_full_to_empty(car, loc, [], [tmpl]) is None


def test_f_to_e_noop_without_for_home_template() -> None:
    loc = _mk_location(id="depot", time_to_unload="1")
    car = _mk_car(load="F", time_at_location="2")
    # Only ForLoading templates exist; no home available.
    tmpls = [EmptyCarBillTemplate(id="ship", kind="ForLoading")]
    assert transition_full_to_empty(car, loc, [], tmpls) is None


# ----- shipment randomization ---------------------------------------------


def test_randomize_shipments_only_at_shipping_locations() -> None:
    mill = _mk_location(id="mill", time_to_load="2")
    depot = _mk_location(id="depot", time_to_unload="1")   # inbound only
    wb_mill = FreightWaybill(id="wb-1", shipper="mill")
    refills = randomize_shipments(
        [mill, depot], [wb_mill],
        rng=random.Random(1), max_per_location=5,
    )
    assert all(r.location_id == "mill" for r in refills)


def test_randomize_shipments_filters_by_shipper() -> None:
    a = _mk_location(id="A", time_to_load="2")
    b = _mk_location(id="B", time_to_load="2")
    wb_a = FreightWaybill(id="wb-A", shipper="A")
    refills = randomize_shipments(
        [a, b], [wb_a], rng=random.Random(1), max_per_location=5,
    )
    a_refills = [r for r in refills if r.location_id == "A"]
    b_refills = [r for r in refills if r.location_id == "B"]
    for r in a_refills:
        assert r.added_waybill_ids == ("wb-A",)
    assert all(not r.added_waybill_ids for r in b_refills)


def test_randomize_shipments_skips_already_assigned() -> None:
    mill = _mk_location(id="mill", time_to_load="2")
    bound = FreightWaybill(
        id="wb-1", shipper="mill", assignedToCarId="c1",
    )
    free = FreightWaybill(id="wb-2", shipper="mill")
    refills = randomize_shipments(
        [mill], [bound, free], rng=random.Random(0), max_per_location=5,
    )
    for r in refills:
        assert "wb-1" not in r.added_waybill_ids


def test_randomize_shipments_skips_already_queued() -> None:
    mill = _mk_location(
        id="mill", time_to_load="2", new_shipments=["wb-1"],
    )
    wb1 = FreightWaybill(id="wb-1", shipper="mill")
    wb2 = FreightWaybill(id="wb-2", shipper="mill")
    refills = randomize_shipments(
        [mill], [wb1, wb2], rng=random.Random(0), max_per_location=5,
    )
    for r in refills:
        assert "wb-1" not in r.added_waybill_ids
