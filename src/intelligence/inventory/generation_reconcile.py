"""Reconcile one published inventory generation against its verified source, once.

A product generation is immutable, so the SQL projection only has to be proven equal
to the in-memory source projection built from the same verified generation once per
pointer/manifest identity rather than on every request. ``reconcile_generation``
runs the complete comparison with the per-request-checked reference port;
``GenerationReconciler`` single-flights it, bounds every wait, caches the outcome for
at most two generations and remembers a failure briefly so a broken generation never
serves and never stampedes SQL.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any

from api.scope import Scope

from .query_adapter import InventoryQueryUnavailableError

_LOGGER = logging.getLogger(__name__)
_PAGE_SIZE = 10_000
_MAX_SUBSCRIPTIONS = 16
_ABSENT_SUBSCRIPTION = "reconcile-absent-subscription"
_ABSENT_ENVIRONMENT = "reconcile-absent-environment"
_UNATTRIBUTABLE_PROBE = "reconcile-unattributable"
_TEXT_PROBES_PER_FIELD = 2
_TEXT_FIELDS = ("resource_group", "resource_type", "resource_name", "resource_id")


class InventoryReconciliationError(InventoryQueryUnavailableError):
    """A generation failed, or could not finish, its reconciliation; it must not serve."""


@dataclass(frozen=True)
class GenerationReconciliation:
    """What a successful reconciliation covered; counts only, never data."""

    row_count: int
    subscription_count: int
    seconds: float
    dimension_probe_count: int = 0
    text_probe_count: int = 0


class GenerationReconciler:
    """Single-flight, bounded, TTL-remembered reconciliation outcomes."""

    def __init__(
        self,
        *,
        wait_seconds: float = 30.0,
        failure_ttl_seconds: float = 30.0,
        max_entries: int = 2,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wait_seconds = wait_seconds
        self._failure_ttl = failure_ttl_seconds
        self._max_entries = max_entries
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._reconciled: OrderedDict[Hashable, GenerationReconciliation] = OrderedDict()
        self._failed: OrderedDict[Hashable, tuple[float, BaseException]] = OrderedDict()
        self._inflight: dict[Hashable, _Flight] = {}
        self.runs = 0

    def ensure(
        self, key: Hashable, run: Callable[[], GenerationReconciliation]
    ) -> GenerationReconciliation:
        """Return once ``key`` is reconciled; raise if it failed, is failing or timed out."""
        with self._lock:
            done = self._reconciled.get(key)
            if done is not None:
                self._reconciled.move_to_end(key)
                return done
            failure = self._failed.get(key)
            if failure is not None:
                if self._monotonic() - failure[0] < self._failure_ttl:
                    raise self._error("Inventory generation failed reconciliation", failure[1])
                del self._failed[key]
            flight = self._inflight.get(key)
            if flight is None:
                flight = self._inflight[key] = _Flight()
                self.runs += 1
                threading.Thread(
                    target=self._run, args=(key, run, flight),
                    name="inventory-generation-reconcile", daemon=True,
                ).start()
        if not flight.done.wait(self._wait_seconds):
            raise InventoryReconciliationError("Inventory generation reconciliation timed out")
        if flight.error is not None:
            raise self._error("Inventory generation failed reconciliation", flight.error)
        assert flight.result is not None
        return flight.result

    def _run(
        self, key: Hashable, run: Callable[[], GenerationReconciliation], flight: _Flight
    ) -> None:
        try:
            result = run()
        except Exception as exc:  # noqa: BLE001 - every failure must fail closed
            _release_frames(exc)
            # Only this package's fixed messages are logged; driver text may carry data.
            _LOGGER.warning(
                "inventory_generation_reconcile_failed error=%s reason=%s", type(exc).__name__,
                str(exc) if isinstance(exc, InventoryQueryUnavailableError) else "unlogged",
            )
            with self._lock:
                self._failed[key] = (self._monotonic(), exc)
                self._failed.move_to_end(key)
                while len(self._failed) > self._max_entries:
                    self._failed.popitem(last=False)
                self._inflight.pop(key, None)
            flight.error = exc
        else:
            with self._lock:
                self._reconciled[key] = result
                self._reconciled.move_to_end(key)
                while len(self._reconciled) > self._max_entries:
                    self._reconciled.popitem(last=False)
                self._failed.pop(key, None)
                self._inflight.pop(key, None)
            flight.result = result
        finally:
            flight.done.set()

    @staticmethod
    def _error(message: str, cause: BaseException) -> InventoryReconciliationError:
        error = InventoryReconciliationError(message)
        error.__cause__ = cause
        return error


class _Flight:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: GenerationReconciliation | None = None
        self.error: BaseException | None = None


def _release_frames(exc: BaseException | None) -> None:
    """Drop tracebacks so a remembered failure never pins estate-sized row sets."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        exc.__traceback__ = None
        exc = exc.__cause__ or exc.__context__


def _differs(what: str) -> InventoryQueryUnavailableError:
    return InventoryQueryUnavailableError(f"Inventory SQL {what} differs from its verified source")


def reconcile_generation(
    checked: Any,
    *,
    served: Any = None,
    deadline_seconds: float = 300.0,
    max_subscriptions: int = _MAX_SUBSCRIPTIONS,
    page_size: int = _PAGE_SIZE,
    monotonic: Callable[[], float] = time.monotonic,
    on_step: Callable[[str], None] | None = None,
    on_tick: Callable[[], None] | None = None,
) -> GenerationReconciliation:
    """Compare the whole SQL generation to its source projection; raise on any difference.

    ``checked`` is the per-request-checked reference port (``InventorySqlReadPort``).
    ``served`` is the port that will serve the generation; it holds no in-memory
    projection, so every response part it derives from published metadata, the live
    catalog or SQL group counts is compared here with the reference's own.
    Every step either returns or raises ``InventoryQueryUnavailableError``.

    ``on_step`` receives the fixed id of each step as it starts, so a caller that must
    attribute a failure (the publisher's candidate gate) knows which probe was running;
    ``on_tick`` runs between probes alongside the deadline check. The API passes neither.
    """
    started = monotonic()
    deadline = started + deadline_seconds
    adapter, service = checked.adapter, checked.source.service
    everything = Scope.unrestricted()

    def tick() -> None:
        if monotonic() > deadline:
            raise InventoryReconciliationError("Inventory generation reconciliation exceeded its time bound")
        if on_tick is not None:
            on_tick()

    def step(name: str) -> None:
        if on_step is not None:
            on_step(name)

    step("listing_scan")
    # 1. The complete generation-pinned listing scan: every row, its order and the totals.
    checked.list_all_resources(everything)
    tick()

    step("listing_pages")
    # 2. The paged listing query (a different SQL path than the scan) over the whole listing.
    expected = checked.source.list_resources(everything, offset=0, limit=None)
    rows = expected["resources"]
    offset = 0
    while True:
        page = adapter.list_resources(everything, offset=offset, limit=page_size)
        window = rows[offset : offset + page_size]
        if (
            page.total != expected["total"] or page.resources != window
            or page.family_availability != expected["family_availability"]
            or list(page.warnings) != expected["warnings"]
        ):
            raise _differs("listing page")
        offset += page_size
        tick()
        if not page.has_more:
            break
    if offset < len(rows):
        raise _differs("listing page count")

    step("family_totals")
    # 3. Family-filtered totals and first rows.
    for family in sorted({row["family"] for row in rows} | {"os", "paas", "software"}):
        family_rows = [row for row in rows if row["family"] == family]
        page = adapter.list_resources(everything, family=family, offset=0, limit=1)
        if page.total != len(family_rows) or page.resources != family_rows[:1]:
            raise _differs("family listing")
    tick()

    step("facets")
    # 4. Facets, represented counts and PaaS groups (checked list path compares them).
    checked.list_resources(everything, offset=0, limit=1)
    checked.list_resources(everything, family="paas", offset=0, limit=1)
    tick()

    step("groups")
    # 5. PaaS group collection and OS group identities.
    _reconcile_paas_groups(adapter, service, everything)
    _reconcile_os_groups(adapter, service, everything)
    tick()

    step("narrative_containment")
    # 6. Narrative aggregates (OS/software groups, lifecycle, PaaS count) and containment.
    narrative = checked.narrative(everything)
    _reconcile_served(served, checked, everything, scans=True, narrative=narrative)
    tick()
    if checked.list_containment(everything) != checked.source.list_containment(everything):
        raise _differs("containment")
    tick()

    step("components")
    # 6b. Declared component mappings: tag attribution over the SQL rows equals the source's.
    # An identity failure both sides raise identically is a data fact, not a divergence.
    try:
        checked.list_components(everything)
    except InventoryQueryUnavailableError:
        raise
    except RuntimeError:
        pass
    tick()

    step("scope_predicates")
    # 7. Scope predicates: an absent subscription is empty; each present subscription's
    # totals, facets and containment equal the source's (bounded, deterministic).
    absent = Scope.from_mapping({"subscription": [_ABSENT_SUBSCRIPTION]})
    absent_page = adapter.list_resources(absent, offset=0, limit=1)
    if absent_page.total != 0 or absent_page.resources:
        raise _differs("scope predicate")
    subscriptions = sorted(
        {str(row.get("subscription_id") or "") for row in rows}
        | {item.subscription_id for item in service.snapshot.software_observations}
    )
    subscriptions = [value for value in subscriptions if value][:max_subscriptions]
    for subscription in subscriptions:
        scope = Scope.from_mapping({"subscription": [subscription]})
        checked.list_resources(scope, offset=0, limit=1)
        _reconcile_served(served, checked, scope)
        if checked.list_containment(scope) != checked.source.list_containment(scope):
            raise _differs("scoped containment")
        tick()

    step("dimension_probes")
    # 8. Dimension predicates: an unattributable dimension must empty every family (never
    # widen to its subscription) and environment must select the same OS/software rows
    # as the source. Each probe runs the complete per-request-checked comparison.
    probes = _dimension_probe_scopes(checked, service, subscriptions)
    for scope in probes:
        checked.list_resources(scope, offset=0, limit=1)
        checked.list_all_resources(scope)
        narrative = checked.narrative(scope)
        _reconcile_served(served, checked, scope, narrative=narrative)
        _reconcile_paas_groups(adapter, service, scope)
        _reconcile_os_groups(adapter, service, scope)
        if checked.list_containment(scope) != checked.source.list_containment(scope):
            raise _differs("dimension containment")
        tick()

    step("text_probes")
    # 9. Non-ASCII text: SQL never casefolds or strips it, so each text filter, identity
    # lookup and group detail over a sample of the generation's own non-ASCII values must
    # equal the source's (bounded by ``_TEXT_PROBES_PER_FIELD`` per field).
    text_probes = _reconcile_text(checked, service, rows, everything, tick, served)

    result = GenerationReconciliation(
        row_count=len(rows), subscription_count=len(subscriptions),
        seconds=monotonic() - started, dimension_probe_count=len(probes),
        text_probe_count=text_probes,
    )
    _LOGGER.info(
        "inventory_generation_reconciled rows=%d subscriptions=%d dimension_probes=%d "
        "text_probes=%d seconds=%.2f",
        result.row_count, result.subscription_count, result.dimension_probe_count,
        result.text_probe_count, result.seconds,
    )
    return result


def _dimension_probe_scopes(checked: Any, service: Any, subscriptions: list[str]) -> list[Scope]:
    """One unattributable-dimension scope, one environment scope and one non-ASCII one.

    An environment SQL cannot compare exactly is matched in Python, so it is probed
    like any other and must equal the source.
    """
    unattributable: dict[str, list[str]] = {"business_service": [_UNATTRIBUTABLE_PROBE]}
    if subscriptions:
        unattributable["subscription"] = [subscriptions[0]]
    probes = [Scope.from_mapping(unattributable)]
    environments = sorted({
        str(row.environment).strip().casefold() for row in service.snapshot.observations
        if str(row.environment).strip()
    } | {str(row.environment).strip().casefold() for row in service.snapshot.software_observations
         if str(row.environment).strip()})
    chosen = [value for value in environments if value.isascii()][:1] or [_ABSENT_ENVIRONMENT]
    chosen += [value for value in environments if not value.isascii()][:1]
    probes.extend(Scope.from_mapping({"environment": [value]}) for value in dict.fromkeys(chosen))
    return probes


def _non_ascii(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and not value.isascii()


def _reconcile_text(
    checked: Any, service: Any, rows: list[dict[str, Any]], everything: Scope,
    tick: Callable[[], None], served: Any = None,
) -> int:
    """Probe the generation's non-ASCII text through every text-matching read path."""
    from .service import resource_group_key

    probes = 0
    samples: dict[str, dict[str, None]] = {field: {} for field in _TEXT_FIELDS}
    for row in rows:
        for field in _TEXT_FIELDS:
            value = row.get(field)
            if _non_ascii(value) and len(samples[field]) < _TEXT_PROBES_PER_FIELD:
                samples[field].setdefault(value)
    filters = {
        "resource_group": "resource_group", "resource_type": "resource_type",
        "resource_name": "query", "resource_id": "query",
    }
    for field, values in samples.items():
        for value in values:
            checked.list_resources(everything, offset=0, limit=1, **{filters[field]: value})
            probes += 1
            if field == "resource_id":
                checked.resolve_asset(everything, value)
                probes += 1
            tick()
    from .models import group_key

    os_keys = list(dict.fromkeys(
        group_key(row.os_name, row.os_version) for row in service.snapshot.observations
        if _non_ascii(row.os_name) or _non_ascii(row.os_version)
    ))[:_TEXT_PROBES_PER_FIELD]
    for key in os_keys:
        checked.os_detail(key, everything, offset=0, limit=10)
        if served is not None:
            _same_detail(
                served.os_detail(key, everything, offset=0, limit=10),
                service.detail(key, everything, offset=0, limit=10), "OS detail",
            )
        probes += 1
    paas_keys = list(dict.fromkeys(
        resource_group_key(row) for row in service.snapshot.resource_observations
        if row.family == "paas" and any(
            _non_ascii(value) for value in (row.resource_type, row.sku, row.tier)
        )
    ))[:_TEXT_PROBES_PER_FIELD]
    for key in paas_keys:
        checked.paas_detail(key, everything, offset=0, limit=10)
        if served is not None:
            _same_detail(
                served.paas_detail(key, everything, offset=0, limit=10),
                service.paas_detail(key, everything, offset=0, limit=10), "PaaS detail",
            )
        probes += 1
    software = list(dict.fromkeys(
        (item.software_name, item.software_version)
        for item in service.snapshot.software_observations
        if _non_ascii(item.software_name) or _non_ascii(item.software_version)
    ))[:_TEXT_PROBES_PER_FIELD]
    for name, version in software:
        checked.software_detail(name, version, everything, offset=0, limit=10)
        if served is not None:
            _same_detail(
                served.software_detail(name, version, everything, offset=0, limit=10),
                service.software_detail(name, version, everything, offset=0, limit=10),
                "software detail",
            )
        probes += 1
    tick()
    return probes


_DETAIL_SAMPLE = 3


def _same_detail(served: Any, expected: Any, what: str) -> None:
    """A served group detail equals the reference's, except per-row citations.

    Per-row ``evidence`` lists are not published to SQL; the served port cites the
    generation instead, so they are the one field excluded from the comparison.
    """
    if (served is None) != (expected is None):
        raise _differs(what)
    if served is None:
        return

    def comparable(result: dict[str, Any]) -> dict[str, Any]:
        data = dict(result["data"])
        for name in ("machines", "installations"):
            if name in data:
                data[name] = [
                    {key: value for key, value in row.items() if key != "evidence"}
                    for row in data[name]
                ]
        return {"data": data, "total": result["total"], "warnings": result["warnings"]}

    if comparable(served) != comparable(expected):
        raise _differs(what)


def _reconcile_served(
    served: Any, checked: Any, scope: Scope, *, scans: bool = False, narrative: Any = None
) -> None:
    """Every response part the served port derives without the source equals the source's.

    ``scans`` adds the full-listing, export and identity comparisons, which read the
    whole generation and so run once, for the unrestricted scope. ``narrative`` is the
    checked port's already-verified narrative for the scope, when the caller has it.
    """
    if served is None:
        return
    try:
        _compare_served(served, checked, scope, scans, narrative)
    except (ValueError, TypeError, KeyError) as exc:
        # A row the served projection cannot even normalize is a difference, never a crash.
        raise _differs("served projection") from exc


def _compare_served(
    served: Any, checked: Any, scope: Scope, scans: bool, narrative: Any
) -> None:
    port, service = checked.source, checked.source.service
    generation = served.generation
    if (generation.generation_id, generation.observed_at, generation.query_version) != (
        service.generation_id, service.observed_at, service.query_version
    ) or generation.family_availability() != service.family_availability():
        raise _differs("generation metadata")
    if served.evidence_observed_at(scope) != service.observed_at:
        raise _differs("evidence timestamp")

    expected_paas = service.paas_collection(scope, offset=0, limit=10_000)
    got_paas = served.paas_collection(scope, offset=0, limit=10_000)
    if (
        got_paas["data"] != expected_paas["data"] or got_paas["total"] != expected_paas["total"]
        or got_paas["warnings"] != expected_paas["warnings"]
    ):
        raise _differs("PaaS collection")
    expected_software = service.software_collection(scope, offset=0, limit=10_000)
    families = [
        ("software", expected_software["data"]["groups"]),
        ("paas", expected_paas["data"]["groups"]),
    ]

    if scans:
        # Row-by-row classification in the reference is the costly part of a reconciliation,
        # so the lifecycle-classified OS projections are compared once, for the whole
        # generation; per-scope OS counts and identities are reconciled by the narrative.
        expected = service.collection(scope, offset=0, limit=10_000)
        got = served.os_collection(scope, offset=0, limit=10_000)
        if (
            got["data"] != expected["data"] or got["total"] != expected["total"]
            or got["warnings"] != expected["warnings"]
        ):
            raise _differs("OS collection")
        families.append(("os", expected["data"]["groups"]))
        for group in expected["data"]["groups"][:_DETAIL_SAMPLE]:
            _same_detail(
                served.os_detail(group["key"], scope, offset=0, limit=10),
                service.detail(group["key"], scope, offset=0, limit=10), "OS detail",
            )
            expected_group = service.lifecycle_group(group["key"], scope)
            got_group = served.os_lifecycle_group(group["key"], scope)
            got_review = served.os_lifecycle_review(group["key"], scope)
            if (
                expected_group is None or got_group is None or got_review is None
                or [(got_group.os_name, got_group.os_version)] != expected_group["identities"]
                or got_group.machine_count != expected_group["machine_count"]
                or got_group.observed_at != service.observed_at
                or got_review.review != service.eol_review.review(
                    got_group.os_name, got_group.os_version
                ).to_dict()
            ):
                raise _differs("OS lifecycle review")
        for group in expected_paas["data"]["groups"][:_DETAIL_SAMPLE]:
            _same_detail(
                served.paas_detail(group["key"], scope, offset=0, limit=10),
                service.paas_detail(group["key"], scope, offset=0, limit=10), "PaaS detail",
            )
        for group in expected_software["data"]["groups"][:_DETAIL_SAMPLE]:
            _same_detail(
                served.software_detail(
                    group["software_name"], group["software_version"], scope, offset=0, limit=10
                ),
                service.software_detail(
                    group["software_name"], group["software_version"], scope, offset=0, limit=10
                ),
                "software detail",
            )

    got_list, expected_list = served.list_resources(scope, offset=0, limit=1), port.list_resources(
        scope, offset=0, limit=1
    )
    if any(
        got_list[name] != expected_list[name] for name in (
            "groups", "group_total", "family_availability", "scope_qualification",
            "observed_at", "query_version", "generation_id", "warnings", "facets",
            "represented_count", "total", "resources",
        )
    ):
        raise _differs("listing metadata")
    for family, groups in families:
        listed = served.list_resources(scope, family=family, offset=0, limit=1)
        if listed["groups"] != groups or listed["group_total"] != len(groups):
            raise _differs("family groups")
    if scans:
        got_all, expected_all = served.list_all_resources(scope), port.list_all_resources(scope)
        if any(
            got_all[name] != expected_all[name] for name in (
                "family_availability", "scope_qualification", "observed_at", "query_version",
                "generation_id", "warnings", "resources", "total",
            )
        ):
            raise _differs("complete listing metadata")
        got_export, expected_export = served.export_rows(scope), port.export_rows(scope)
        if (got_export.generation_id, got_export.query_version, got_export.observed_at) != (
            expected_export.generation_id, expected_export.query_version,
            expected_export.observed_at,
        ):
            raise _differs("export metadata")
        if expected_all["resources"]:
            resource_id = expected_all["resources"][0]["resource_id"]
            got_asset, expected_asset = (
                served.resolve_asset(scope, resource_id), port.resolve_asset(scope, resource_id)
            )
            if (
                got_asset.resource != expected_asset.resource
                or (got_asset.observed_at, got_asset.generation_id, got_asset.query_version)
                != (
                    expected_asset.observed_at, expected_asset.generation_id,
                    expected_asset.query_version,
                )
            ):
                raise _differs("asset metadata")
    got_narrative = served.narrative(scope)
    expected_narrative = narrative if narrative is not None else checked.narrative(scope)
    if (
        got_narrative.observed_at != expected_narrative.observed_at
        or got_narrative.query_version != expected_narrative.query_version
        or {k: v for k, v in got_narrative.aggregates.items() if k != "evidence"}
        != {k: v for k, v in expected_narrative.aggregates.items() if k != "evidence"}
    ):
        raise _differs("narrative")


def _reconcile_paas_groups(adapter: Any, service: Any, scope: Scope) -> None:
    sql_groups = adapter.list_paas_groups(scope)
    expected = service.paas_collection(scope, offset=0, limit=None)
    data = expected["data"]
    if (
        sql_groups.total != expected["total"]
        or sql_groups.row_count != data["source_status"]["paas"]["row_count"]
        or any(sql_groups.data[key] != data[key] for key in sql_groups.data)
    ):
        raise _differs("PaaS groups")


def _reconcile_os_groups(adapter: Any, service: Any, scope: Scope) -> None:
    from .models import group_key

    sql_groups = {group["key"]: group for group in adapter.list_os_groups(scope).groups}
    expected: dict[str, dict[str, Any]] = {}
    for row in service._scoped(scope):
        key = group_key(row.os_name, row.os_version)
        group = expected.setdefault(key, {
            "identities": set(), "machine_count": 0, "observed_at": row.observed_at,
        })
        group["identities"].add((row.os_name, row.os_version))
        group["machine_count"] += 1
        group["observed_at"] = max(group["observed_at"], row.observed_at)
    if set(expected) != set(sql_groups):
        raise _differs("OS groups")
    for key, group in expected.items():
        sql = sql_groups[key]
        if (
            group["identities"] != {(sql["os_name"], sql["os_version"])}
            or group["machine_count"] != sql["machine_count"]
            or group["observed_at"] != sql["observed_at"]
        ):
            raise _differs("OS groups")
