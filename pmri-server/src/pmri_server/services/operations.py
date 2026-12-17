"""JSON services for the Operations Pro roster files.

Topics ``operations-cars`` / ``operations-engines`` /
``operations-locations`` each expose a plain CRUD surface over the
matching :class:`~pmri_server.operations_store.OperationsStore` roster.

Wire shape per topic::

    # list:
    { "type": "<topic>", "method": "list" }
    # get:
    { "type": "<topic>", "method": "get", "data": { "id": "..." } }
    # create / update:
    { "type": "<topic>", "method": "put",
      "data": { "id": "...", "<field>": "...", ... } }
    # delete:
    { "type": "<topic>", "method": "delete",
      "data": { "id": "..." } }

Fields map to the Pydantic model's field names (``roadName``,
``roadNumber``, ``locationId``, etc. -- JMRI's wire shape). Any
unknown keys in the ``put`` payload land in the model's ``extra``
dict and round-trip verbatim.

The store is attached to the server context by
:func:`attach_operations_store` on the first call that needs it; tests
can also wire ``ctx._operations_store`` directly for isolation.
"""
from __future__ import annotations

from typing import Any

from pmri_core.persistence.operations_xml import (
    Car, Commodity, EmptyCarBillTemplate, Engine, FreightWaybill, Location,
    OperationsConfig, Route, RouteLocation, Station, Train, TrainStop,
)

from pmri_server.operations_store import OperationsStore
from pmri_server.service import JsonService, JsonServiceError


def _resolve_store(ctx: Any) -> OperationsStore:
    """Return the ctx's OperationsStore, constructing one lazily if the
    caller only wired a Profile. Raises 500 when neither is available."""
    override = getattr(ctx, "_operations_store", None)
    if isinstance(override, OperationsStore):
        return override
    # Fall back: if a profile is present on the ctx (via config_store
    # or _roster_profile) build the store on first use.
    store = getattr(ctx, "config_store", None)
    profile = getattr(store, "profile", None) if store is not None else None
    if profile is None:
        profile = getattr(ctx, "_roster_profile", None)
    if profile is None:
        raise JsonServiceError(500, "no active profile for operations store")
    built = OperationsStore(profile=profile)
    ctx._operations_store = built
    return built


def _require(data: dict[str, Any] | None, *keys: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise JsonServiceError(400, "operations request requires a JSON object")
    missing = [k for k in keys if not data.get(k)]
    if missing:
        raise JsonServiceError(
            400, f"operations request missing field(s): {', '.join(missing)}",
        )
    return data


def _model_payload[M](cls: type[M], data: dict[str, Any]) -> M:
    """Construct a Pydantic model from the wire payload.

    Unknown keys go into ``extra`` so JMRI-level attributes we don't yet
    model (schedules, kernels, loads, ...) still round-trip.
    """
    known_fields = set(cls.model_fields)   # type: ignore[attr-defined]
    aliases = {
        (info.alias or name): name
        for name, info in cls.model_fields.items()   # type: ignore[attr-defined]
    }
    init: dict[str, Any] = {"extra": {}}
    for k, v in data.items():
        if k in known_fields or k in aliases:
            init[k] = v
        else:
            init["extra"][k] = str(v)
    return cls.model_validate(init)   # type: ignore[attr-defined]


def _to_wire[M](model: M) -> dict[str, Any]:
    """Shape the model back to the wire JSON. Uses JMRI's attribute
    aliases (``roadName`` etc.) so clients that read our output see the
    same keys they'd use on write."""
    raw = model.model_dump(mode="json", by_alias=True, exclude_none=False)  # type: ignore[attr-defined]
    extras = raw.pop("extra", {}) or {}
    for k, v in extras.items():
        raw.setdefault(k, v)
    return raw


# ----- cars ---------------------------------------------------------------


def _car_from_payload(data: dict[str, Any]) -> Car:
    """Build a Car from the wire payload. ``allowedCommodities`` is a
    list of commodity ids and may arrive as a repeated form field
    (``list[str]``) or as a comma-joined string from a plain text
    input; both shapes are normalised here."""
    raw = (
        data.get("allowedCommodities")
        if data.get("allowedCommodities") is not None
        else data.get("allowed_commodities")
    )
    ids: list[str] = []
    if isinstance(raw, list):
        for x in raw:
            for s in str(x).split(","):
                if s.strip():
                    ids.append(s.strip())
    elif isinstance(raw, str) and raw:
        ids = [s.strip() for s in raw.split(",") if s.strip()]
    scalar_data = {
        k: v for k, v in data.items()
        if k not in ("allowedCommodities", "allowed_commodities")
    }
    car = _model_payload(Car, scalar_data)
    car.allowed_commodities = ids
    return car


class OperationsCarsService(JsonService):
    topic = "operations-cars"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(c) for c in store.cars()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        car = store.car(str(data["id"]))
        if car is None:
            raise JsonServiceError(404, f"no car with id {data['id']!r}")
        return _to_wire(car)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _car_from_payload(data)
        store = _resolve_store(self.ctx)
        store.upsert_car(model)
        fresh = store.car(model.id)
        return _to_wire(fresh or model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_car(str(data["id"]))
        if not existed:
            raise JsonServiceError(404, f"no car with id {data['id']!r}")
        return {"id": data["id"], "deleted": True}


# ----- engines ------------------------------------------------------------


class OperationsEnginesService(JsonService):
    topic = "operations-engines"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(e) for e in store.engines()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        engine = store.engine(str(data["id"]))
        if engine is None:
            raise JsonServiceError(404, f"no engine with id {data['id']!r}")
        return _to_wire(engine)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _model_payload(Engine, data)
        store = _resolve_store(self.ctx)
        store.upsert_engine(model)
        return _to_wire(model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_engine(str(data["id"]))
        if not existed:
            raise JsonServiceError(404, f"no engine with id {data['id']!r}")
        return {"id": data["id"], "deleted": True}


# ----- locations ----------------------------------------------------------


def _coalesce_id_list(data: dict[str, Any], *keys: str) -> list[str]:
    """Pull ``data[k]`` for the first matching key and normalise into a
    list of non-empty id strings. Handles list-of-strings (API clients /
    repeated form fields) and comma-joined strings (plain text inputs)."""
    raw: Any = None
    for k in keys:
        if data.get(k) is not None:
            raw = data[k]
            break
    out: list[str] = []
    if isinstance(raw, list):
        for x in raw:
            for s in str(x).split(","):
                if s.strip():
                    out.append(s.strip())
    elif isinstance(raw, str) and raw:
        out = [s.strip() for s in raw.split(",") if s.strip()]
    return out


def _location_from_payload(data: dict[str, Any]) -> Location:
    commodities_in = _coalesce_id_list(
        data, "commoditiesIn", "commodities_in",
    )
    commodities_out = _coalesce_id_list(
        data, "commoditiesOut", "commodities_out",
    )
    new_shipments = _coalesce_id_list(
        data, "newShipments", "new_shipments",
    )
    scalar = {
        k: v for k, v in data.items()
        if k not in (
            "commoditiesIn", "commodities_in",
            "commoditiesOut", "commodities_out",
            "newShipments", "new_shipments",
        )
    }
    loc = _model_payload(Location, scalar)
    loc.commodities_in = commodities_in
    loc.commodities_out = commodities_out
    loc.new_shipments = new_shipments
    return loc


class OperationsLocationsService(JsonService):
    topic = "operations-locations"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(l) for l in store.locations()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        location = store.location(str(data["id"]))
        if location is None:
            raise JsonServiceError(
                404, f"no location with id {data['id']!r}",
            )
        return _to_wire(location)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _location_from_payload(data)
        # Phase A: a location that neither loads nor unloads is an error.
        def _is_zero(x: str) -> bool:
            try:
                return int(str(x or "").strip() or "0") == 0
            except ValueError:
                return False
        if _is_zero(model.time_to_load) and _is_zero(model.time_to_unload):
            # Only enforce if at least one commodity list is non-empty --
            # a location with no commodity assignment on either side is
            # still allowed as a yard / staging / interchange.
            if model.commodities_in or model.commodities_out:
                raise JsonServiceError(
                    400,
                    "timeToLoad and timeToUnload cannot both be 0 when "
                    "commoditiesIn or commoditiesOut is populated.",
                )
        store = _resolve_store(self.ctx)
        store.upsert_location(model)
        fresh = store.location(model.id)
        return _to_wire(fresh or model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_location(str(data["id"]))
        if not existed:
            raise JsonServiceError(
                404, f"no location with id {data['id']!r}",
            )
        return {"id": data["id"], "deleted": True}


# ----- stations -----------------------------------------------------------


class OperationsStationsService(JsonService):
    topic = "operations-stations"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(s) for s in store.stations()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        station = store.station(str(data["id"]))
        if station is None:
            raise JsonServiceError(
                404, f"no station with id {data['id']!r}",
            )
        return _to_wire(station)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _model_payload(Station, data)
        # Phase A: drop-off is a subset of siding capacity.
        if model.drop_off_capacity and model.siding_capacity:
            try:
                if int(model.drop_off_capacity) > int(model.siding_capacity):
                    raise JsonServiceError(
                        400,
                        "dropOffCapacity cannot exceed sidingCapacity "
                        f"({model.drop_off_capacity} > {model.siding_capacity})",
                    )
            except ValueError:
                pass
        store = _resolve_store(self.ctx)
        store.upsert_station(model)
        return _to_wire(model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_station(str(data["id"]))
        if not existed:
            raise JsonServiceError(
                404, f"no station with id {data['id']!r}",
            )
        return {"id": data["id"], "deleted": True}


# ----- routes -------------------------------------------------------------


def _route_to_wire(route: Route) -> dict[str, Any]:
    """Shape a Route for the wire, flattening its ``locations`` list
    into per-stop dicts. Mirrors the dedicated field name rather than
    relying on the generic ``_to_wire`` helper so clients get a stable
    ``stops`` key rather than a Pydantic-dumped camelCase list."""
    raw = _to_wire(route)
    stops = raw.pop("locations", None) or []
    # Each stop already in alias form via model_dump(by_alias=True).
    raw["stops"] = stops
    return raw


def _route_from_payload(data: dict[str, Any]) -> Route:
    """Build a Route from the wire payload, pulling ``stops`` out as
    the ordered RouteLocation list.

    Accepts either ``stops`` (our preferred key) or ``locations`` (what
    the Pydantic model dump happens to emit under ``by_alias=True``) so
    clients can re-post what they received.
    """
    stops_raw = data.get("stops")
    if stops_raw is None:
        stops_raw = data.get("locations") or []
    stops: list[RouteLocation] = []
    if isinstance(stops_raw, list):
        for row in stops_raw:
            if isinstance(row, dict):
                stops.append(_model_payload(RouteLocation, row))
    # Build the Route from the remaining scalar fields.
    scalar_data = {
        k: v for k, v in data.items()
        if k not in ("stops", "locations")
    }
    route = _model_payload(Route, scalar_data)
    route.locations = stops
    return route


class OperationsRoutesService(JsonService):
    topic = "operations-routes"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_route_to_wire(r) for r in store.routes()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        route = store.route(str(data["id"]))
        if route is None:
            raise JsonServiceError(404, f"no route with id {data['id']!r}")
        return _route_to_wire(route)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        route = _route_from_payload(data)
        store = _resolve_store(self.ctx)
        store.upsert_route(route)
        # Re-read to get the stops with their server-assigned sequence
        # numbers + synthesised ids so the client sees the authoritative
        # shape on the response.
        fresh = store.route(route.id)
        return _route_to_wire(fresh or route)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_route(str(data["id"]))
        if not existed:
            raise JsonServiceError(404, f"no route with id {data['id']!r}")
        return {"id": data["id"], "deleted": True}


# ----- trains -------------------------------------------------------------


_VALID_DAYS = {"M", "Tu", "W", "Th", "F", "Sa", "Su"}
_VALID_TRAIN_STATUSES = {"Pending", "Ready", "Departed", "Arrived"}


def _train_from_payload(data: dict[str, Any]) -> Train:
    """Build a Train from the wire payload, extracting the per-stop
    schedule list from the ``stops`` key (fallback ``trainStops``).
    Mirrors :func:`_route_from_payload`.
    """
    stops_raw = data.get("stops")
    if stops_raw is None:
        stops_raw = data.get("trainStops") or []
    stops: list[TrainStop] = []
    if isinstance(stops_raw, list):
        for row in stops_raw:
            if isinstance(row, dict):
                stops.append(_model_payload(TrainStop, row))
    days = _coalesce_id_list(data, "daysOfWeek", "days_of_week")
    scalar_data = {
        k: v for k, v in data.items()
        if k not in (
            "stops", "trainStops", "daysOfWeek", "days_of_week",
        )
    }
    train = _model_payload(Train, scalar_data)
    train.stops = stops
    train.days_of_week = days
    return train


class OperationsTrainsService(JsonService):
    topic = "operations-trains"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(t) for t in store.trains()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        train = store.train(str(data["id"]))
        if train is None:
            raise JsonServiceError(404, f"no train with id {data['id']!r}")
        return _to_wire(train)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _train_from_payload(data)
        if model.status and model.status not in _VALID_TRAIN_STATUSES:
            raise JsonServiceError(
                400,
                "train status must be one of "
                f"{sorted(_VALID_TRAIN_STATUSES)} (got {model.status!r})",
            )
        bad_days = [d for d in model.days_of_week if d not in _VALID_DAYS]
        if bad_days:
            raise JsonServiceError(
                400,
                f"daysOfWeek entries must be one of {sorted(_VALID_DAYS)} "
                f"(got invalid: {bad_days})",
            )
        store = _resolve_store(self.ctx)
        store.upsert_train(model)
        fresh = store.train(model.id)
        return _to_wire(fresh or model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_train(str(data["id"]))
        if not existed:
            raise JsonServiceError(404, f"no train with id {data['id']!r}")
        return {"id": data["id"], "deleted": True}


# ----- commodities --------------------------------------------------------


def _commodity_from_payload(data: dict[str, Any]) -> Commodity:
    """Build a Commodity from the wire payload. The compatible-car-types
    list lives under ``compatibleCarTypes`` (alias) / ``compatible_car_types``
    and arrives as either a list of strings or a comma-joined string
    (form posts coalesce the multi-value field to one string)."""
    raw_types = (
        data.get("compatibleCarTypes")
        if data.get("compatibleCarTypes") is not None
        else data.get("compatible_car_types")
    )
    types: list[str] = []
    if isinstance(raw_types, list):
        # Each element may itself be a comma-string from a form post.
        for x in raw_types:
            for s in str(x).split(","):
                if s.strip():
                    types.append(s.strip())
    elif isinstance(raw_types, str) and raw_types:
        types = [s.strip() for s in raw_types.split(",") if s.strip()]
    scalar_data = {
        k: v for k, v in data.items()
        if k not in ("compatibleCarTypes", "compatible_car_types")
    }
    commodity = _model_payload(Commodity, scalar_data)
    commodity.compatible_car_types = types
    return commodity


class OperationsCommoditiesService(JsonService):
    topic = "operations-commodities"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(c) for c in store.commodities()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        commodity = store.commodity(str(data["id"]))
        if commodity is None:
            raise JsonServiceError(
                404, f"no commodity with id {data['id']!r}",
            )
        return _to_wire(commodity)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _commodity_from_payload(data)
        if model.priority and model.priority not in ("1", "2", "3"):
            raise JsonServiceError(
                400,
                f"commodity priority must be 1, 2, or 3 (got {model.priority!r})",
            )
        store = _resolve_store(self.ctx)
        # Enforce: commodity names are unique (case-insensitive).
        # An additional qualifier ("Cut Lumber" vs "Lumber") is fine
        # because it changes the stored name.
        if model.name:
            clash = next(
                (
                    c for c in store.commodities()
                    if c.id != model.id
                    and (c.name or "").strip().lower()
                    == model.name.strip().lower()
                ),
                None,
            )
            if clash is not None:
                raise JsonServiceError(
                    400,
                    f"A commodity named {model.name!r} already exists "
                    f"(id={clash.id!r}); use a distinct qualifier.",
                )
        store.upsert_commodity(model)
        fresh = store.commodity(model.id)
        return _to_wire(fresh or model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_commodity(str(data["id"]))
        if not existed:
            raise JsonServiceError(
                404, f"no commodity with id {data['id']!r}",
            )
        return {"id": data["id"], "deleted": True}


# ----- operations config (singleton) --------------------------------------


class OperationsConfigService(JsonService):
    """Layout-wide Operations settings. Singleton -- ``get`` returns
    the single row (seeded with defaults when absent); ``put`` writes
    it in place. ``list`` is an alias for ``get`` so clients can
    discover the record consistently.

    When ``operatingDate`` changes, emits ``fast_clock.day_changed``
    so Phase B subscribers (car aging, staging turnover, pickup/dropoff
    list regen) can react. Only fires on actual date changes -- a
    no-op save of the same date stays silent.
    """

    topic = "operations-config"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(store.operations_config())]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        store = _resolve_store(self.ctx)
        return _to_wire(store.operations_config())

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        payload = dict(data or {})
        payload.setdefault("id", "operations-config")
        model = _model_payload(OperationsConfig, payload)
        if model.extra_name_affix_mode and model.extra_name_affix_mode not in (
            "prefix", "suffix",
        ):
            raise JsonServiceError(
                400,
                "extraNameAffixMode must be 'prefix' or 'suffix' "
                f"(got {model.extra_name_affix_mode!r})",
            )
        store = _resolve_store(self.ctx)
        previous = store.operations_config()
        store.upsert_operations_config(model)
        # Fire day_changed only when the operating date actually moved.
        if (
            model.operating_date
            and model.operating_date != previous.operating_date
        ):
            await _emit_day_changed(self.ctx, model.operating_date)
        return _to_wire(store.operations_config())


async def _emit_day_changed(ctx: Any, iso_date: str) -> None:
    """Resolve the ctx's FastClock bean and emit day_changed with the
    parsed date. No-op (logged) when the bean or parsed date is
    unavailable -- Phase A keeps this best-effort so the signal is in
    place for Phase B subscribers to wire up."""
    import datetime as _dt
    import logging
    _log = logging.getLogger(__name__)
    try:
        parts = iso_date.split("-")
        new_date = _dt.date(int(parts[0]), int(parts[1]), int(parts[2]))
    except (ValueError, IndexError):
        _log.debug(
            "operations-config: operatingDate %r not ISO, skipping day_changed",
            iso_date,
        )
        return
    fast_clock = getattr(ctx, "fast_clock", None)
    if fast_clock is None:
        _log.debug(
            "operations-config: no fast_clock on ctx; day_changed not emitted",
        )
        return
    announce = getattr(fast_clock, "announce_day_changed", None)
    if announce is None:
        return
    await announce(new_date)


# ----- freight waybills ---------------------------------------------------


def _parse_route_entries(raw: Any) -> list[str]:
    """Normalise a route list. Accepts list[str] or pipe-joined string
    (``*|*|B|C``). Empty entries and ``*`` are preserved as the
    anywhere-slot sentinel."""
    out: list[str] = []
    if isinstance(raw, list):
        for x in raw:
            s = str(x).strip()
            out.append(s or "*")
    elif isinstance(raw, str) and raw:
        for s in raw.split("|"):
            s = s.strip()
            out.append(s or "*")
    return out


def _freight_waybill_from_payload(data: dict[str, Any]) -> FreightWaybill:
    raw_route = data.get("route")
    route = _parse_route_entries(raw_route) if raw_route is not None else []
    scalar = {k: v for k, v in data.items() if k != "route"}
    waybill = _model_payload(FreightWaybill, scalar)
    waybill.route = route
    return waybill


def _validate_freight_waybill(
    waybill: FreightWaybill, stations: list[Station],
    locations: list[Location],
) -> None:
    """Raise JsonServiceError 400 on violations of the spec's save-time
    rules. Caller supplies the current station / location rosters so
    membership checks are done without re-dispatching."""
    station_ids = {s.id for s in stations}
    # Rule: at least one of to_station / from_station must be a defined station.
    to_is_defined = waybill.to_station in station_ids
    from_is_defined = waybill.from_station in station_ids
    if not (to_is_defined or from_is_defined):
        raise JsonServiceError(
            400,
            "At least one of toStation / fromStation must be a defined "
            "station id.",
        )
    # Rule: when the station is defined AND has Spur locations, the
    # shipper / consignee must reference one of those spurs. If the
    # station has no spurs (yard / staging only), free text is allowed
    # -- the industry is implicitly off-layout.
    def _spurs_at(station_id: str) -> list[Location]:
        return [
            l for l in locations
            if l.station_id == station_id
            and (l.kind or "").lower() == "spur"
        ]
    if to_is_defined and waybill.consignee:
        spurs = _spurs_at(waybill.to_station)
        if spurs and waybill.consignee not in {l.id for l in spurs}:
            raise JsonServiceError(
                400,
                f"consignee {waybill.consignee!r} is not a Spur location "
                f"at toStation {waybill.to_station!r}.",
            )
    if from_is_defined and waybill.shipper:
        spurs = _spurs_at(waybill.from_station)
        if spurs and waybill.shipper not in {l.id for l in spurs}:
            raise JsonServiceError(
                400,
                f"shipper {waybill.shipper!r} is not a Spur location "
                f"at fromStation {waybill.from_station!r}.",
            )
    # Rule: route endpoints must match to/from stations when they are
    # defined. Route may be empty if the user hasn't filled it in.
    if waybill.route:
        if to_is_defined:
            last = waybill.route[-1]
            if last != "*" and last != waybill.to_station:
                raise JsonServiceError(
                    400,
                    f"route last entry {last!r} must match toStation "
                    f"{waybill.to_station!r}.",
                )
        if from_is_defined:
            first = waybill.route[0]
            if first != "*" and first != waybill.from_station:
                raise JsonServiceError(
                    400,
                    f"route first entry {first!r} must match fromStation "
                    f"{waybill.from_station!r}.",
                )


class OperationsFreightWaybillsService(JsonService):
    topic = "operations-freight-waybills"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(w) for w in store.freight_waybills()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        waybill = store.freight_waybill(str(data["id"]))
        if waybill is None:
            raise JsonServiceError(
                404, f"no freight waybill with id {data['id']!r}",
            )
        return _to_wire(waybill)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _freight_waybill_from_payload(data)
        store = _resolve_store(self.ctx)
        _validate_freight_waybill(
            model, list(store.stations()), list(store.locations()),
        )
        store.upsert_freight_waybill(model)
        fresh = store.freight_waybill(model.id)
        return _to_wire(fresh or model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_freight_waybill(str(data["id"]))
        if not existed:
            raise JsonServiceError(
                404, f"no freight waybill with id {data['id']!r}",
            )
        return {"id": data["id"], "deleted": True}


# ----- empty car bill templates -------------------------------------------


class OperationsEmptyCarBillsService(JsonService):
    topic = "operations-empty-car-bills"

    async def on_list(self, data: dict[str, Any] | None) -> list[dict[str, Any]]:
        store = _resolve_store(self.ctx)
        return [_to_wire(t) for t in store.empty_car_bill_templates()]

    async def on_get(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        template = store.empty_car_bill_template(str(data["id"]))
        if template is None:
            raise JsonServiceError(
                404, f"no empty-car-bill template with id {data['id']!r}",
            )
        return _to_wire(template)

    async def on_put(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        model = _model_payload(EmptyCarBillTemplate, data)
        if model.kind and model.kind not in ("ForLoading", "ForHome"):
            raise JsonServiceError(
                400,
                "kind must be 'ForLoading' or 'ForHome' "
                f"(got {model.kind!r})",
            )
        store = _resolve_store(self.ctx)
        # Enforce: at most one ForLoading template exists.
        if model.kind == "ForLoading":
            existing = [
                t for t in store.empty_car_bill_templates()
                if t.kind == "ForLoading" and t.id != model.id
            ]
            if existing:
                raise JsonServiceError(
                    400,
                    "A 'ForLoading' template already exists "
                    f"(id={existing[0].id!r}); only one is allowed.",
                )
        # Enforce: ForHome station must have yard drop-off capacity.
        if model.kind == "ForHome" and model.station_id:
            station = store.station(model.station_id)
            if station is None:
                raise JsonServiceError(
                    400, f"station {model.station_id!r} not found.",
                )
            has_yard = any(
                l.kind == "yard" for l in store.locations()
                if l.station_id == model.station_id
            )
            has_drop = bool(
                (station.drop_off_capacity or "").strip()
                and int(station.drop_off_capacity) > 0
            ) if (station.drop_off_capacity or "").strip().isdigit() else False
            if not (has_yard or has_drop):
                raise JsonServiceError(
                    400,
                    f"ForHome template station {model.station_id!r} must "
                    "have a Yard location or a positive dropOffCapacity.",
                )
        store.upsert_empty_car_bill_template(model)
        fresh = store.empty_car_bill_template(model.id)
        return _to_wire(fresh or model)

    async def on_delete(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = _require(data, "id")
        store = _resolve_store(self.ctx)
        existed = store.remove_empty_car_bill_template(str(data["id"]))
        if not existed:
            raise JsonServiceError(
                404, f"no empty-car-bill template with id {data['id']!r}",
            )
        return {"id": data["id"], "deleted": True}
