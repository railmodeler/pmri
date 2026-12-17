"""In-memory + on-disk JMRI Operations Pro state.

Owns the six operations files that JMRI persists (cars, engines,
locations, routes, trains, setup) and exposes CRUD operations at the
level the JSON services need. Follows the same pattern as
:class:`pmri_server.config_store.ConfigStore`: load on construction,
every mutation re-serialises the owning file to disk so a
crash-restart sees the committed state.

Each roster lives in its own XML file under ``<profile>/operations/``
so a locations edit doesn't rewrite the whole cars file. That matches
JMRI's own layout.
"""
from __future__ import annotations

import logging
import pathlib
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field

from pmri_core.persistence.operations_xml import (
    Car,
    Commodity,
    EmptyCarBillTemplate,
    Engine,
    FreightWaybill,
    Location,
    OperationsConfig,
    OperationsFile,
    Route,
    Station,
    Train,
    empty_operations,
    load_operations,
    remove_car,
    remove_commodity,
    remove_empty_car_bill_template,
    remove_engine,
    remove_freight_waybill,
    remove_location,
    remove_route,
    remove_station,
    remove_train,
    save_operations,
    upsert_car,
    upsert_commodity,
    upsert_empty_car_bill_template,
    upsert_engine,
    upsert_freight_waybill,
    upsert_location,
    upsert_operations_config,
    upsert_route,
    upsert_station,
    upsert_train,
)
from pmri_core.persistence.profile import Profile

_log = logging.getLogger(__name__)


# File family -> on-disk filename under ``<profile>/operations/``.
# These names match JMRI Java's OperationsXml defaults so a profile
# authored by PMRI stays readable by JMRI and vice versa.
_CAR_ROSTER = "OperationsCarRoster.xml"
_ENGINE_ROSTER = "OperationsEngineRoster.xml"
_LOCATION_ROSTER = "OperationsLocationRoster.xml"
_ROUTE_ROSTER = "OperationsRouteRoster.xml"
_TRAIN_ROSTER = "OperationsTrainRoster.xml"
# PMRI-specific: the global commodity registry. Not part of the JMRI
# Operations file family -- JMRI has no equivalent concept.
_COMMODITY_ROSTER = "OperationsCommodityRoster.xml"
# PMRI-specific: the OperationsConfig singleton. Lives in its own file
# so it round-trips independently of the rosters; matches JMRI's
# Operations.xml setup-file name.
_SETUP = "Operations.xml"
# PMRI-specific: the global freight-waybill library + empty-car-bill
# template library. Co-located in the same file since both are
# low-churn reference data.
_WAYBILLS = "OperationsWaybills.xml"


def _rolling_backup(path: pathlib.Path) -> None:
    """Keep one ``.bak`` + one ``.bak2`` sibling before overwriting *path*.

    Matches the panel-edit service's safety net so an Operations
    mutation gone wrong can always be recovered by hand.
    """
    if not path.is_file():
        return
    bak = path.with_suffix(path.suffix + ".bak")
    bak2 = path.with_suffix(path.suffix + ".bak2")
    if bak.is_file():
        try:
            if bak2.is_file():
                bak2.unlink()
            bak.rename(bak2)
        except OSError:
            pass
    try:
        shutil.copy2(path, bak)
    except OSError:
        pass


def _load_or_empty(path: pathlib.Path) -> OperationsFile:
    if not path.is_file():
        return empty_operations()
    try:
        return load_operations(path)
    except Exception as e:  # noqa: BLE001
        _log.warning(
            "OperationsStore: failed to parse %s (%s); starting empty",
            path, e,
        )
        return empty_operations()


@dataclass
class OperationsStore:
    """In-memory + on-disk operations rosters, per profile."""

    profile: Profile
    _cars: OperationsFile = field(init=False)
    _engines: OperationsFile = field(init=False)
    _locations: OperationsFile = field(init=False)
    _routes: OperationsFile = field(init=False)
    _trains: OperationsFile = field(init=False)
    _commodities: OperationsFile = field(init=False)
    _setup: OperationsFile = field(init=False)
    _waybills: OperationsFile = field(init=False)

    def __post_init__(self) -> None:
        self.profile.ensure()
        self.profile.operations_dir.mkdir(parents=True, exist_ok=True)
        self._cars = _load_or_empty(self.profile.operations_dir / _CAR_ROSTER)
        self._engines = _load_or_empty(
            self.profile.operations_dir / _ENGINE_ROSTER,
        )
        self._locations = _load_or_empty(
            self.profile.operations_dir / _LOCATION_ROSTER,
        )
        self._routes = _load_or_empty(
            self.profile.operations_dir / _ROUTE_ROSTER,
        )
        self._trains = _load_or_empty(
            self.profile.operations_dir / _TRAIN_ROSTER,
        )
        self._commodities = _load_or_empty(
            self.profile.operations_dir / _COMMODITY_ROSTER,
        )
        self._setup = _load_or_empty(
            self.profile.operations_dir / _SETUP,
        )
        self._waybills = _load_or_empty(
            self.profile.operations_dir / _WAYBILLS,
        )

    # ----- read ------------------------------------------------------------

    def cars(self) -> Iterable[Car]:
        return self._cars.cars()

    def car(self, car_id: str) -> Car | None:
        return next((c for c in self._cars.cars() if c.id == car_id), None)

    def engines(self) -> Iterable[Engine]:
        return self._engines.engines()

    def engine(self, engine_id: str) -> Engine | None:
        return next(
            (e for e in self._engines.engines() if e.id == engine_id), None,
        )

    def locations(self) -> Iterable[Location]:
        return self._locations.locations()

    def location(self, location_id: str) -> Location | None:
        return next(
            (l for l in self._locations.locations() if l.id == location_id),
            None,
        )

    def stations(self) -> Iterable[Station]:
        return self._locations.stations()

    def station(self, station_id: str) -> Station | None:
        return next(
            (s for s in self._locations.stations() if s.id == station_id),
            None,
        )

    # ----- write -----------------------------------------------------------

    def upsert_car(self, car: Car) -> None:
        upsert_car(self._cars, car)
        self._flush_cars()

    def remove_car(self, car_id: str) -> bool:
        existed = remove_car(self._cars, car_id)
        if existed:
            self._flush_cars()
        return existed

    def upsert_engine(self, engine: Engine) -> None:
        upsert_engine(self._engines, engine)
        self._flush_engines()

    def remove_engine(self, engine_id: str) -> bool:
        existed = remove_engine(self._engines, engine_id)
        if existed:
            self._flush_engines()
        return existed

    def upsert_location(self, location: Location) -> None:
        upsert_location(self._locations, location)
        self._flush_locations()

    def remove_location(self, location_id: str) -> bool:
        existed = remove_location(self._locations, location_id)
        if existed:
            self._flush_locations()
        return existed

    def upsert_station(self, station: Station) -> None:
        upsert_station(self._locations, station)
        self._flush_locations()

    def remove_station(self, station_id: str) -> bool:
        existed = remove_station(self._locations, station_id)
        if existed:
            self._flush_locations()
        return existed

    def routes(self) -> Iterable[Route]:
        return self._routes.routes()

    def route(self, route_id: str) -> Route | None:
        return next((r for r in self._routes.routes() if r.id == route_id), None)

    def upsert_route(self, route: Route) -> None:
        upsert_route(self._routes, route)
        self._flush_routes()

    def remove_route(self, route_id: str) -> bool:
        existed = remove_route(self._routes, route_id)
        if existed:
            self._flush_routes()
        return existed

    def trains(self) -> Iterable[Train]:
        return self._trains.trains()

    def train(self, train_id: str) -> Train | None:
        return next((t for t in self._trains.trains() if t.id == train_id), None)

    def upsert_train(self, train: Train) -> None:
        upsert_train(self._trains, train)
        self._flush_trains()

    def remove_train(self, train_id: str) -> bool:
        existed = remove_train(self._trains, train_id)
        if existed:
            self._flush_trains()
        return existed

    def commodities(self) -> Iterable[Commodity]:
        return self._commodities.commodities()

    def commodity(self, commodity_id: str) -> Commodity | None:
        return next(
            (c for c in self._commodities.commodities() if c.id == commodity_id),
            None,
        )

    def upsert_commodity(self, commodity: Commodity) -> None:
        upsert_commodity(self._commodities, commodity)
        self._flush_commodities()

    def remove_commodity(self, commodity_id: str) -> bool:
        existed = remove_commodity(self._commodities, commodity_id)
        if existed:
            self._flush_commodities()
        return existed

    def operations_config(self) -> OperationsConfig:
        return self._setup.operations_config()

    def upsert_operations_config(self, config: OperationsConfig) -> None:
        upsert_operations_config(self._setup, config)
        self._flush_setup()

    def freight_waybills(self) -> Iterable[FreightWaybill]:
        return self._waybills.freight_waybills()

    def freight_waybill(self, waybill_id: str) -> FreightWaybill | None:
        return next(
            (
                w for w in self._waybills.freight_waybills()
                if w.id == waybill_id
            ),
            None,
        )

    def upsert_freight_waybill(self, waybill: FreightWaybill) -> None:
        upsert_freight_waybill(self._waybills, waybill)
        self._flush_waybills()

    def remove_freight_waybill(self, waybill_id: str) -> bool:
        existed = remove_freight_waybill(self._waybills, waybill_id)
        if existed:
            self._flush_waybills()
        return existed

    def empty_car_bill_templates(self) -> Iterable[EmptyCarBillTemplate]:
        return self._waybills.empty_car_bill_templates()

    def empty_car_bill_template(
        self, template_id: str,
    ) -> EmptyCarBillTemplate | None:
        return next(
            (
                t for t in self._waybills.empty_car_bill_templates()
                if t.id == template_id
            ),
            None,
        )

    def upsert_empty_car_bill_template(
        self, template: EmptyCarBillTemplate,
    ) -> None:
        upsert_empty_car_bill_template(self._waybills, template)
        self._flush_waybills()

    def remove_empty_car_bill_template(self, template_id: str) -> bool:
        existed = remove_empty_car_bill_template(
            self._waybills, template_id,
        )
        if existed:
            self._flush_waybills()
        return existed

    # ----- internals -------------------------------------------------------

    def _flush_cars(self) -> None:
        path = self.profile.operations_dir / _CAR_ROSTER
        _rolling_backup(path)
        save_operations(path, self._cars)

    def _flush_engines(self) -> None:
        path = self.profile.operations_dir / _ENGINE_ROSTER
        _rolling_backup(path)
        save_operations(path, self._engines)

    def _flush_locations(self) -> None:
        path = self.profile.operations_dir / _LOCATION_ROSTER
        _rolling_backup(path)
        save_operations(path, self._locations)

    def _flush_routes(self) -> None:
        path = self.profile.operations_dir / _ROUTE_ROSTER
        _rolling_backup(path)
        save_operations(path, self._routes)

    def _flush_trains(self) -> None:
        path = self.profile.operations_dir / _TRAIN_ROSTER
        _rolling_backup(path)
        save_operations(path, self._trains)

    def _flush_commodities(self) -> None:
        path = self.profile.operations_dir / _COMMODITY_ROSTER
        _rolling_backup(path)
        save_operations(path, self._commodities)

    def _flush_setup(self) -> None:
        path = self.profile.operations_dir / _SETUP
        _rolling_backup(path)
        save_operations(path, self._setup)

    def _flush_waybills(self) -> None:
        path = self.profile.operations_dir / _WAYBILLS
        _rolling_backup(path)
        save_operations(path, self._waybills)
