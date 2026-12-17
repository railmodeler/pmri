"""Phase B — day-roll orchestration service.

Exposes ``operations-day-roll`` with:

* ``method="get"`` / ``"list"`` -- returns the current day-roll status
  (operating date, day of week, car / waybill counts).
* ``method="put"`` with ``action="advance"`` and optional ``days``
  (default 1) -- runs the full day-roll flow and persists mutations.

Flow, per the Phase A spec:

1. Increment ``time_at_location`` for every car at a commodity-handling
   location by ``days``.
2. Fire the F→E state-machine transition where cars qualify
   (``time_at_location > time_to_unload``), releasing their freight
   waybills and binding a For Home empty bill.
3. Fire the E→F transition where cars qualify
   (``time_at_location > time_to_load`` + matching waybill on
   ``new_shipments``). Loaded cars have the picked waybill bound to
   them and that waybill is removed from the location's queue.
4. Randomly refill each commodities-out location's ``new_shipments``
   from the library (0..N per location, per spec).
5. Reset scheduled trains (non-Extras, non-staging) from
   ``Arrived`` → ``Pending`` and wipe their manifest. Staging
   turnover is deferred to Phase C.
6. Advance ``OperationsConfig.operating_date`` by the delta.

All steps run against a snapshot of the live stores; mutations are
applied through the store's upsert / remove methods so persistence
survives restart.
"""
from __future__ import annotations

import datetime as _dt
import logging
import random
from typing import Any

from pmri_core.operations.day_roll import (
    advance_time_at_locations,
    randomize_shipments,
    transition_empty_to_full,
    transition_full_to_empty,
)
from pmri_core.persistence.operations_xml import (
    Car,
    OperationsConfig,
)

from pmri_server.service import JsonService, JsonServiceError
from pmri_server.services.operations import _resolve_store, _to_wire

_log = logging.getLogger(__name__)


def _int(value: str | int | None, default: int = 0) -> int:
    if value is None:
        return default
    s = str(value).strip()
    if not s:
        return default
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def _parse_date(iso: str) -> _dt.date | None:
    try:
        parts = iso.split("-")
        return _dt.date(int(parts[0]), int(parts[1]), int(parts[2]))
    except (ValueError, IndexError):
        return None


def _day_of_week(iso: str) -> str:
    d = _parse_date(iso) if iso else None
    if d is None:
        return ""
    return ["M", "Tu", "W", "Th", "F", "Sa", "Su"][d.weekday()]


def _status_payload(store: Any) -> dict[str, Any]:
    config: OperationsConfig = store.operations_config()
    cars = list(store.cars())
    waybills = list(store.freight_waybills())
    full = sum(1 for c in cars if (c.load or "").upper() == "F")
    empty = sum(1 for c in cars if (c.load or "").upper() != "F")
    assigned = sum(1 for w in waybills if w.assigned_to_car_id)
    return {
        "operatingDate": config.operating_date,
        "dayOfWeek": _day_of_week(config.operating_date),
        "carCount": len(cars),
        "fullCount": full,
        "emptyCount": empty,
        "waybillCount": len(waybills),
        "waybillsAssigned": assigned,
    }


class OperationsDayRollService(JsonService):
    topic = "operations-day-roll"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_status_payload(store)]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        store = _resolve_store(self.ctx)
        return _status_payload(store)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        action = str((data or {}).get("action") or "advance")
        if action != "advance":
            raise JsonServiceError(
                400, f"unknown action {action!r}; expected 'advance'",
            )
        days = _int((data or {}).get("days", 1), default=1)
        if days < 1:
            raise JsonServiceError(400, "days must be >= 1")
        store = _resolve_store(self.ctx)
        rng = random.Random()
        locations = list(store.locations())
        cars = list(store.cars())
        library = list(store.freight_waybills())
        templates = list(store.empty_car_bill_templates())
        # 1. Aging: bump time_at_location for cars at commodity locs.
        aged = advance_time_at_locations(cars, locations, days=days)
        aged_by_id = {c.id: c for c in aged}
        changes = {c.id: c for c in aged if c.time_at_location
                   != next((o.time_at_location for o in cars if o.id == c.id), "")}
        # 2 + 3. Run transitions on the aged state. We scan both ways;
        # a car can't both load and unload in the same pass. The caller
        # applies mutations via the store.
        locs_by_id = {l.id: l for l in locations}
        working_library = list(library)   # mutated in-place when a wb binds
        ef_mutations = []
        fe_mutations = []
        shipments_consumed: dict[str, list[str]] = {}   # loc_id -> wb ids
        for car in aged:
            loc = locs_by_id.get(car.location_id)
            if loc is None:
                continue
            # Prefer F→E when the car is full, else try E→F.
            if (car.load or "").upper() == "F":
                mut = transition_full_to_empty(
                    car, loc, working_library, templates, rng=rng,
                )
                if mut is None:
                    continue
                fe_mutations.append(mut)
                aged_by_id[car.id] = mut.car
                # Reflect released waybill in the working copy.
                for w in mut.waybill_upserts:
                    for i, existing in enumerate(working_library):
                        if existing.id == w.id:
                            working_library[i] = w
                            break
            else:
                mut = transition_empty_to_full(
                    car, loc, working_library, rng=rng,
                )
                if mut is None:
                    continue
                ef_mutations.append(mut)
                aged_by_id[car.id] = mut.car
                for w in mut.waybill_upserts:
                    for i, existing in enumerate(working_library):
                        if existing.id == w.id:
                            working_library[i] = w
                            break
                    # The waybill was on loc.new_shipments -- record so we
                    # can prune the queue after.
                    shipments_consumed.setdefault(loc.id, []).append(w.id)
        # Persist cars that changed (aged OR flipped).
        touched_car_ids: set[str] = set()
        for original in cars:
            latest = aged_by_id.get(original.id, original)
            if (
                latest.time_at_location != original.time_at_location
                or latest.load != original.load
                or latest.empty_bill_template_id
                != original.empty_bill_template_id
            ):
                store.upsert_car(latest)
                touched_car_ids.add(latest.id)
        # Persist waybill bindings / releases.
        for mut in [*ef_mutations, *fe_mutations]:
            for w in mut.waybill_upserts:
                store.upsert_freight_waybill(w)
        # Update locations whose new_shipments queue shrank.
        for loc_id, consumed in shipments_consumed.items():
            loc = locs_by_id.get(loc_id)
            if loc is None:
                continue
            pruned = [w for w in loc.new_shipments if w not in consumed]
            if pruned != list(loc.new_shipments):
                store.upsert_location(
                    loc.model_copy(update={"new_shipments": pruned}),
                )
                locs_by_id[loc_id] = loc.model_copy(
                    update={"new_shipments": pruned},
                )
        # 4. Shipment refill. Use the up-to-date library / locations so
        # we don't re-pick waybills that just bound to cars this pass.
        refills = randomize_shipments(
            list(locs_by_id.values()), working_library, rng=rng,
        )
        for refill in refills:
            loc = locs_by_id.get(refill.location_id)
            if loc is None:
                continue
            new_queue = list(loc.new_shipments) + list(refill.added_waybill_ids)
            store.upsert_location(
                loc.model_copy(update={"new_shipments": new_queue}),
            )
        # 5. Scheduled-train status reset.
        trains_reset: list[str] = []
        for train in list(store.trains()):
            if (train.status or "") != "Arrived":
                continue
            if (train.train_class or "").upper() == "X":
                # Extras are auto-deleted on day-roll (phase D); for
                # now we leave them in place but don't reset.
                continue
            store.upsert_train(train.model_copy(update={
                "status": "Pending",
                "actual_departure_time": "",
                "assigned_car_ids": [],
            }))
            trains_reset.append(train.id)
        # 6. Advance operating date.
        config = store.operations_config()
        current_date = _parse_date(config.operating_date) or _dt.date.today()
        new_date = current_date + _dt.timedelta(days=days)
        store.upsert_operations_config(config.model_copy(update={
            "operating_date": new_date.isoformat(),
        }))
        # Emit the day_changed signal if the fast clock is wired up.
        fast_clock = getattr(self.ctx, "fast_clock", None)
        announce = getattr(fast_clock, "announce_day_changed", None)
        if announce is not None:
            await announce(new_date)
        return {
            "operatingDate": new_date.isoformat(),
            "dayOfWeek": _day_of_week(new_date.isoformat()),
            "daysAdvanced": days,
            "carsAged": len(touched_car_ids),
            "emptyToFull": len(ef_mutations),
            "fullToEmpty": len(fe_mutations),
            "shipmentsRefilled": sum(len(r.added_waybill_ids) for r in refills),
            "trainsReset": trains_reset,
        }
