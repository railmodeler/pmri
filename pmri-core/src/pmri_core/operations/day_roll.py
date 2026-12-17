"""Phase B — Car aging + E↔F state machine + shipment randomization.

Pure functions. Each takes the current state as inputs and returns new
objects; the caller (:class:`pmri_server.services.operations_day_roll.
OperationsDayRollService`) persists the mutations via the operations
store.

The module intentionally does **not** turn staging or regenerate the
pickup / dropoff lists -- those land in Phase C alongside the train
builder rewrite. The day-roll service orchestrates these primitives
plus the train-status reset.
"""
from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from pmri_core.persistence.operations_xml import (
    Car,
    EmptyCarBillTemplate,
    FreightWaybill,
    Location,
)

# Load codes. Spec uses "E" / "F" (CHAR) matching JMRI Operations.
LOAD_EMPTY = "E"
LOAD_FULL = "F"


@dataclass(frozen=True, slots=True)
class CarMutation:
    """A single mutation produced by one of the transition helpers.

    The caller applies the mutation via the operations store: upsert
    the car, upsert (or de-assign) the waybill. ``note`` is a
    human-readable description for logging / UI feedback.
    """

    car: Car
    waybill_upserts: tuple[FreightWaybill, ...] = ()
    note: str = ""


def _is_commodity_location(loc: Location) -> bool:
    """True when a location handles commodity load / unload -- cars at
    such locations age. Yard / staging / interchange locations have
    ``time_to_load = time_to_unload = 0`` and skip aging."""
    return _int(loc.time_to_load) > 0 or _int(loc.time_to_unload) > 0


def _int(value: str | int, default: int = 0) -> int:
    try:
        return int(str(value or "").strip() or default)
    except (TypeError, ValueError):
        return default


def _set(model: object, **updates: object) -> object:
    """Pydantic-model copy helper.

    Uses field names (snake_case) on the ``update`` dict since
    ``model_copy`` ignores aliases. Coerces ints to the model's
    string-attr convention transparently so callers can pass plain
    ints.
    """
    normalised = {
        k: ("" if v is None else str(v) if not isinstance(v, (list, tuple)) else v)
        for k, v in updates.items()
    }
    return model.model_copy(update=normalised)   # type: ignore[attr-defined]


# ---------- aging -----------------------------------------------------------


def advance_time_at_locations(
    cars: Iterable[Car], locations: Iterable[Location], *, days: int = 1,
) -> list[Car]:
    """Bump ``time_at_location`` by ``days`` for every car currently at
    a commodity-handling location. Cars with ``time_at_location == 0``
    (reserved: in-transit or just-flipped-ready-for-pickup) are also
    bumped by the same delta -- they move to day 1, so aging starts
    when the car is actually dwelling. Caller persists only the cars
    whose time_at_location changed.

    Idempotent for ``days == 0``.
    """
    if days <= 0:
        return list(cars)
    locs_by_id = {l.id: l for l in locations}
    out: list[Car] = []
    for car in cars:
        loc = locs_by_id.get(car.location_id)
        if loc is None or not _is_commodity_location(loc):
            out.append(car)
            continue
        new_time = _int(car.time_at_location) + days
        out.append(_set(car, time_at_location=new_time))
    return out


# ---------- E -> F  (load) --------------------------------------------------


def _pick_shipment_waybill(
    location: Location, library: Sequence[FreightWaybill], car: Car,
    *, rng: random.Random,
) -> FreightWaybill | None:
    """Pick a waybill from the location's ``new_shipments`` queue that
    is (a) still in the library, (b) unassigned, (c) matches the car's
    type and allowed commodities. Returns ``None`` if nothing fits.

    The waybill is **not** popped here -- the caller does that. This
    keeps the function pure and testable without side-effects on the
    Location model.
    """
    lib_by_id = {w.id: w for w in library}
    for wb_id in location.new_shipments:
        wb = lib_by_id.get(wb_id)
        if wb is None:
            continue
        if wb.assigned_to_car_id:
            continue
        if wb.car_type and car.type and wb.car_type != car.type:
            continue
        if not _car_accepts_commodity(car, wb.commodity_id):
            continue
        return wb
    return None


def _car_accepts_commodity(car: Car, commodity_id: str) -> bool:
    if not commodity_id:
        return True
    if (car.allow_any_commodity or "").strip().lower() == "true":
        return True
    return commodity_id in car.allowed_commodities


def transition_empty_to_full(
    car: Car, location: Location, library: Sequence[FreightWaybill],
    *, rng: random.Random | None = None,
) -> CarMutation | None:
    """If *car* qualifies for E→F at *location*, return the mutation.

    Preconditions:

    * ``car.load`` is empty (``""`` or ``"E"``).
    * ``location.time_to_load > 0``.
    * ``car.time_at_location > location.time_to_load``.
    * A matching library waybill is on the location's ``new_shipments``
      queue.

    On success, the returned mutation holds:

    * ``car`` -- same car with ``load=F``, ``time_at_location=0``,
      ``empty_bill_template_id`` cleared.
    * ``waybill_upserts`` -- the picked waybill with
      ``assigned_to_car_id`` set to ``car.id``.

    Caller also pops the waybill from ``location.new_shipments`` after
    applying the mutation.
    """
    if (car.load or LOAD_EMPTY).upper() == LOAD_FULL:
        return None
    ttl = _int(location.time_to_load)
    if ttl <= 0:
        return None
    if _int(car.time_at_location) <= ttl:
        return None
    rng = rng or random.Random()
    waybill = _pick_shipment_waybill(location, library, car, rng=rng)
    if waybill is None:
        return None
    new_car = _set(
        car, load=LOAD_FULL, time_at_location=0, empty_bill_template_id="",
    )
    bound = waybill.model_copy(update={"assigned_to_car_id": car.id})
    return CarMutation(
        car=new_car,
        waybill_upserts=(bound,),
        note=(
            f"E->F: car {car.id} loaded at {location.id} with "
            f"waybill {waybill.id}"
        ),
    )


# ---------- F -> E  (unload) ------------------------------------------------


def _pick_for_home_template(
    car: Car, templates: Sequence[EmptyCarBillTemplate],
    *, rng: random.Random,
) -> EmptyCarBillTemplate | None:
    """Pick a 'For Home' template routing the car back. Prefers a
    template whose station matches the car's ``home_station``; falls
    back to a random choice when no match or no home station."""
    home = (car.home_station or "").strip()
    candidates = [t for t in templates if t.kind == "ForHome"]
    if not candidates:
        return None
    if home:
        matched = [t for t in candidates if t.station_id == home]
        if matched:
            return rng.choice(matched)
    return rng.choice(candidates)


def _current_waybill_for(
    car: Car, library: Sequence[FreightWaybill],
) -> FreightWaybill | None:
    return next(
        (w for w in library if w.assigned_to_car_id == car.id), None,
    )


def transition_full_to_empty(
    car: Car, location: Location, library: Sequence[FreightWaybill],
    templates: Sequence[EmptyCarBillTemplate],
    *, rng: random.Random | None = None,
) -> CarMutation | None:
    """If *car* qualifies for F→E at *location*, return the mutation.

    Preconditions:

    * ``car.load == "F"``.
    * ``location.time_to_unload > 0``.
    * ``car.time_at_location > location.time_to_unload``.
    * A 'For Home' template exists (matching ``home_station`` when set).

    On success:

    * Car flips to ``load=E``, ``time_at_location=0``,
      ``empty_bill_template_id`` = the picked template's id.
    * The currently-assigned freight waybill (if any) is released
      (``assigned_to_car_id`` cleared), returning it to the library
      pool for reuse.
    """
    if (car.load or "").upper() != LOAD_FULL:
        return None
    ttu = _int(location.time_to_unload)
    if ttu <= 0:
        return None
    if _int(car.time_at_location) <= ttu:
        return None
    rng = rng or random.Random()
    template = _pick_for_home_template(car, templates, rng=rng)
    if template is None:
        return None
    new_car = _set(
        car,
        load=LOAD_EMPTY,
        time_at_location=0,
        empty_bill_template_id=template.id,
    )
    waybill_upserts: tuple[FreightWaybill, ...] = ()
    current = _current_waybill_for(car, library)
    if current is not None:
        released = current.model_copy(update={"assigned_to_car_id": ""})
        waybill_upserts = (released,)
    return CarMutation(
        car=new_car,
        waybill_upserts=waybill_upserts,
        note=(
            f"F->E: car {car.id} unloaded at {location.id} with "
            f"home template {template.id}"
        ),
    )


# ---------- shipment randomization ------------------------------------------


@dataclass(frozen=True, slots=True)
class ShipmentRefill:
    """Added waybill ids for one location. Caller appends them to the
    location's ``new_shipments`` and persists."""

    location_id: str
    added_waybill_ids: tuple[str, ...]


def randomize_shipments(
    locations: Iterable[Location], library: Sequence[FreightWaybill],
    *, rng: random.Random | None = None,
    max_per_location: int = 3,
) -> list[ShipmentRefill]:
    """For every location that loads cars (``time_to_load > 0``),
    sample 0..max_per_location unassigned library waybills whose
    ``shipper`` matches the location's id, and return the ids to add.

    Already-queued waybills on ``location.new_shipments`` are kept
    (not re-picked). Waybills bound to a car are skipped.
    """
    rng = rng or random.Random()
    out: list[ShipmentRefill] = []
    for loc in locations:
        if _int(loc.time_to_load) <= 0:
            continue
        already = set(loc.new_shipments)
        candidates = [
            w for w in library
            if w.shipper == loc.id
            and not w.assigned_to_car_id
            and w.id not in already
        ]
        if not candidates:
            continue
        count = rng.randint(0, min(len(candidates), max_per_location))
        if count == 0:
            continue
        picked = rng.sample(candidates, count)
        out.append(ShipmentRefill(
            location_id=loc.id,
            added_waybill_ids=tuple(w.id for w in picked),
        ))
    return out
