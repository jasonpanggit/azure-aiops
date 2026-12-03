"""Project exact inventory and telemetry facts into bounded advisory evidence."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from ontology.relationship_builder import _group_id, _normalize_tag_value

from .contracts import MAX_CANDIDATE_PAIRS
from .monitor_evidence import (
    MonitorBindingMap,
    MonitorIdentityBindings,
    _build_monitor_identity_bindings,
    _normalize_role,
    _normalize_target,
)

_DEPENDENCY_TAG = "aiops.dependencyResourceIds"
_APPLICATION_MEMBER_PREDICATE = "member_of"
_PREDICATE = "depends_on"
_MAX_PROJECTED_SOURCE_FACTS = 25_000
_TagState = Literal["absent", "valid", "unverified"]


def project_application_dependency_evidence(
    *,
    scope: str,
    batch_source_generation_id: str,
    observed_at: datetime,
    application_entities: Iterable[Mapping[str, Any]],
    deterministic_relationships: Iterable[Mapping[str, Any]],
    inventory_records: Iterable[Mapping[str, Any]],
    app_dependency_rows: Iterable[Mapping[str, Any]] | None,
    monitor_identity_bindings: MonitorIdentityBindings | MonitorBindingMap,
    inventory_generation_id: str,
    monitor_generation_id: str,
    generation_binding_verified: bool = False,
    inventory_observed_at: datetime | None = None,
    max_age: timedelta = timedelta(hours=24),
) -> dict[str, Any]:
    """Create exact Application ``depends_on`` candidates from source facts.

    Monitor role/target labels are accepted only through separate explicit
    ``monitor_identity_bindings`` to inventory resource IDs. Legacy flat
    bindings are revalidated against their retained inventory and observations.
    Physical resources resolve to an Application only through existing,
    in-scope ``member_of`` relationships corroborated by an explicit resource
    or parent-scope Application tag. Provenance carries source generation IDs
    separately from the batch generation; the latter is trusted only when the
    caller has durably bound the refreshed source manifest to its run.
    """

    trusted_scope = _required(scope, "scope")
    batch_generation = _required(
        batch_source_generation_id, "batch_source_generation_id"
    )
    inventory_generation = _required(
        inventory_generation_id, "inventory_generation_id"
    )
    monitor_generation = _required(monitor_generation_id, "monitor_generation_id")
    _aware(observed_at, "observed_at")
    if max_age <= timedelta(0):
        raise ValueError("max_age must be positive")
    inventory_time = inventory_observed_at or observed_at
    _aware(inventory_time, "inventory_observed_at")

    entities = list(application_entities)
    uncertainties: set[str] = set()
    applications: set[str] = set()
    unverified_applications: set[str] = set()
    application_names: dict[str, set[str]] = defaultdict(set)
    parent_entities: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    scoped_entities: list[Mapping[str, Any]] = []
    for entity in entities:
        entity_type = str(entity.get("entity_type") or "").casefold()
        if entity_type in {"resourcegroup", "subscription"}:
            parent_id = _identity(entity.get("resource_id") or entity.get("entity_id"))
            if parent_id:
                parent_entities[parent_id].append(entity)
            continue
        if entity_type != "application":
            continue
        entity_id = _identity(entity.get("resource_id") or entity.get("entity_id"))
        entity_scope = _record_scope(entity, trusted_scope)
        if entity_scope == "foreign":
            continue
        if not entity_id:
            uncertainties.add("application_entity_identity_unverified")
            continue
        if entity_scope == "unverified":
            uncertainties.add("application_entity_scope_unverified")
            unverified_applications.add(entity_id)
            continue
        lifecycle = _record_lifecycle(entity)
        if lifecycle == "unverified":
            uncertainties.add("application_entity_lifecycle_unverified")
            unverified_applications.add(entity_id)
            continue
        scoped_entities.append(entity)
        if lifecycle == "active":
            applications.add(entity_id)
            name = entity.get("name")
            normalized_name = _normalize_tag_value(name) if isinstance(name, str) else ""
            if not normalized_name:
                uncertainties.add("application_entity_name_unverified")
                unverified_applications.add(entity_id)
            else:
                application_names[entity_id].add(normalized_name)
    for entity_id, names in application_names.items():
        if len(names) != 1:
            uncertainties.add("application_entity_name_unverified")
            unverified_applications.add(entity_id)
    name_owners: dict[str, set[str]] = defaultdict(set)
    for entity_id, names in application_names.items():
        if entity_id not in unverified_applications:
            name_owners[next(iter(names))].add(entity_id)
    for owners in name_owners.values():
        if len(owners) > 1:
            uncertainties.add("application_entity_name_ambiguous")
            unverified_applications.update(owners)
    applications.difference_update(unverified_applications)

    raw_inventory = list(inventory_records)
    inventory_by_id: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    unverified_inventory_ids: set[str] = set()
    for row in raw_inventory:
        resource_id = _identity(row.get("resource_id") or row.get("id"))
        if resource_id and _inventory_resource_in_scope(
            resource_id, row, trusted_scope
        ):
            inventory_by_id[resource_id].append(row)
        elif resource_id:
            uncertainties.add("inventory_resource_out_of_scope")
            if _resource_id_subscription(resource_id) == _scope_subscription(trusted_scope):
                unverified_inventory_ids.add(resource_id)
    for resource_id, rows in inventory_by_id.items():
        if len(rows) > 1 and _inventory_rows_conflict(
            rows, inventory_generation, inventory_time
        ):
            uncertainties.add("inventory_duplicate_resource_conflict")
            unverified_inventory_ids.add(resource_id)

    physical_to_application: dict[str, set[str]] = defaultdict(set)
    unverified_membership_assets: set[str] = set()
    unverified_membership_provenance: set[str] = set()
    membership_declarations: dict[str, tuple[_TagState, str]] = {}
    for relationship in deterministic_relationships:
        if str(relationship.get("predicate") or "").casefold() != (
            _APPLICATION_MEMBER_PREDICATE
        ):
            continue
        asset_id = _identity(relationship.get("subject_id"))
        application_id = _identity(relationship.get("object_id"))
        membership_scope = _record_scope(relationship, trusted_scope)
        if membership_scope == "foreign":
            continue
        if not asset_id:
            uncertainties.add("application_membership_identity_unverified")
            continue
        if membership_scope == "unverified":
            uncertainties.add("application_membership_scope_unverified")
            unverified_membership_assets.add(asset_id)
            continue
        lifecycle = _record_lifecycle(relationship)
        if lifecycle == "retired":
            continue
        if lifecycle == "unverified":
            uncertainties.add("application_membership_lifecycle_unverified")
            unverified_membership_assets.add(asset_id)
            continue
        if application_id not in applications:
            uncertainties.add("application_membership_identity_unverified")
            unverified_membership_assets.add(asset_id)
            continue
        if asset_id not in membership_declarations:
            membership_declarations[asset_id] = _membership_declaration(
                asset_id,
                inventory_by_id,
                unverified_inventory_ids,
                parent_entities,
                trusted_scope,
            )
        declaration_state, declaration_name = membership_declarations[asset_id]
        if (
            declaration_state != "valid"
            or declaration_name != next(iter(application_names[application_id]))
        ):
            unverified_membership_provenance.add(asset_id)
            unverified_membership_assets.add(asset_id)
            continue
        physical_to_application[asset_id].add(application_id)
    for asset_id in unverified_membership_assets:
        physical_to_application.pop(asset_id, None)

    facts: dict[str, dict[str, Any]] = {}
    pair_origins: dict[tuple[str, str, str], set[str]] = defaultdict(set)

    for resource_id, rows in sorted(inventory_by_id.items()):
        asset_apps = physical_to_application.get(resource_id, set())
        if resource_id in unverified_inventory_ids:
            if resource_id in unverified_membership_provenance:
                uncertainties.add("application_membership_provenance_unverified")
            continue
        row = rows[0]
        tags = _tags(_inventory_payload(row))
        declarations = [
            value for name, value in tags.items()
            if str(name).casefold() == _DEPENDENCY_TAG.casefold()
        ]
        if len({_fingerprint(value) for value in declarations}) > 1:
            uncertainties.add("dependency_declaration_conflict")
            continue
        declaration = declarations[0] if declarations else None
        if declaration is None:
            continue
        if len(asset_apps) != 1:
            if resource_id in unverified_membership_provenance:
                uncertainties.add("application_membership_provenance_unverified")
            uncertainties.add(
                "inventory_application_binding_ambiguous"
                if asset_apps
                else "inventory_application_binding_missing"
            )
            continue
        try:
            targets = json.loads(declaration) if isinstance(declaration, str) else declaration
        except (TypeError, ValueError):
            uncertainties.add("dependency_declaration_malformed")
            continue
        if (
            not isinstance(targets, list)
            or len(targets) > MAX_CANDIDATE_PAIRS
            or any(not isinstance(value, str) for value in targets)
        ):
            uncertainties.add("dependency_declaration_invalid")
            continue
        subject = next(iter(asset_apps))
        for target_value in targets:
            target_resource = _identity(target_value)
            if not target_resource:
                uncertainties.add("dependency_target_missing")
                continue
            if target_resource not in inventory_by_id:
                uncertainties.add("dependency_target_out_of_scope")
                continue
            target_apps = physical_to_application.get(target_resource, set())
            if len(target_apps) != 1:
                if target_resource in unverified_membership_provenance:
                    uncertainties.add("application_membership_provenance_unverified")
                uncertainties.add(
                    "inventory_target_binding_ambiguous"
                    if target_apps
                    else "inventory_target_binding_missing"
                )
                continue
            pair = (subject, _PREDICATE, next(iter(target_apps)))
            if pair[0] == pair[2]:
                uncertainties.add("self_dependency_abstained")
                continue
            source_generation = str(
                row.get("source_generation_id") or inventory_generation
            ).strip()
            timestamp = _inventory_timestamp(row, inventory_time)
            expires_at = _expiry(timestamp, max_age)
            if timestamp is None or expires_at is None:
                uncertainties.add("source_observation_stale_or_timestamp_invalid")
                continue
            fresh = _fresh(timestamp, observed_at, max_age)
            valid_generation = source_generation == inventory_generation
            fingerprint = _fingerprint(_inventory_payload(row))
            evidence = _evidence_record(
                pair=pair,
                scope=trusted_scope,
                batch_generation=batch_generation,
                source="azure-resource-graph:dependency-tag",
                source_system="Azure Resource Graph inventory tags",
                origin_fingerprint=fingerprint,
                original_source_generation_id=source_generation,
                observed_at=timestamp,
                expires_at=expires_at,
                supports=bool(generation_binding_verified and fresh and valid_generation),
                uncertainty=(
                    ""
                    if generation_binding_verified and fresh and valid_generation
                    else _reason(
                        fresh=fresh,
                        generation_valid=valid_generation,
                        generation_bound=generation_binding_verified,
                    )
                ),
                lineage={
                    "inventory_resource_id": resource_id,
                    "declared_target_resource_id": target_resource,
                    "tag_key": _DEPENDENCY_TAG,
                },
            )
            _add_fact(facts, pair_origins, pair, evidence)
            if not evidence["supports"]:
                uncertainties.add(str(evidence["uncertainty"]))

    monitor_rows = None if app_dependency_rows is None else list(app_dependency_rows)
    monitor_inventory_ids = set(inventory_by_id)
    role_index, target_index = _monitor_binding_indexes(
        monitor_identity_bindings,
        subscription_id=_scope_subscription(trusted_scope),
        monitor_rows=monitor_rows,
        inventory_records=raw_inventory,
    )
    if monitor_rows is None:
        uncertainties.add("azure_monitor_dependencies_unavailable")
    elif not monitor_rows:
        uncertainties.add("azure_monitor_dependencies_empty")
    else:
        for row in monitor_rows:
            if "SyntheticSource" not in row:
                uncertainties.add("dependency_observation_synthetic_source_missing")
                continue
            synthetic_source = row["SyntheticSource"]
            if synthetic_source is not None and not isinstance(synthetic_source, str):
                uncertainties.add("dependency_observation_synthetic_source_invalid")
                continue
            if _synthetic(synthetic_source):
                uncertainties.add("synthetic_dependency_observation_excluded")
                continue
            monitor_time = _timestamp(row.get("TimeGenerated"), None)
            if monitor_time is None:
                uncertainties.add("dependency_observation_timestamp_missing")
                continue
            expires_at = _expiry(monitor_time, max_age)
            if expires_at is None:
                uncertainties.add("source_observation_stale_or_timestamp_invalid")
                continue
            emitter_resource = _identity(row.get("_ResourceId"))
            if not emitter_resource or emitter_resource not in monitor_inventory_ids:
                uncertainties.add("dependency_emitter_resource_unbound")
                continue
            subscription = str(row.get("_SubscriptionId") or "").strip().casefold()
            if subscription and not _subscription_in_scope(trusted_scope, subscription):
                uncertainties.add("dependency_observation_out_of_scope")
                continue
            role_resource = _resolve_binding(
                role_index, _normalize_role(row.get("AppRoleName"))
            )
            target_resource = _resolve_binding(
                target_index, _normalize_target(row.get("Target"))
            )
            if not role_resource or not target_resource:
                uncertainties.add("dependency_monitor_identity_binding_missing")
                continue
            if role_resource != emitter_resource:
                uncertainties.add("dependency_emitter_binding_mismatch")
                continue
            if role_resource not in monitor_inventory_ids or target_resource not in inventory_by_id:
                uncertainties.add("dependency_monitor_identity_out_of_scope")
                continue
            emitting_apps = physical_to_application.get(role_resource, set())
            target_apps = physical_to_application.get(target_resource, set())
            if len(emitting_apps) != 1 or len(target_apps) != 1:
                if (
                    role_resource in unverified_membership_provenance
                    or target_resource in unverified_membership_provenance
                ):
                    uncertainties.add("application_membership_provenance_unverified")
                uncertainties.add(
                    "dependency_monitor_identity_binding_ambiguous"
                    if emitting_apps or target_apps
                    else "dependency_monitor_application_binding_missing"
                )
                continue
            pair = (
                next(iter(emitting_apps)),
                _PREDICATE,
                next(iter(target_apps)),
            )
            if pair[0] == pair[2]:
                uncertainties.add("self_dependency_abstained")
                continue
            fresh = _fresh(monitor_time, observed_at, max_age)
            # This fixed Logs API response has no source-generation column.
            # Bind the observation to this server-created query window, never
            # to an arbitrary field a caller attached to a fixture/wrapper.
            original_generation = monitor_generation
            valid_generation = original_generation == monitor_generation
            # Hash only the fixed public AppDependencies projection. Arbitrary
            # caller metadata cannot alter source identity or independence.
            fingerprint = _fingerprint(
                {
                    key: row.get(key)
                    for key in (
                        "TimeGenerated",
                        "Id",
                        "OperationId",
                        "_ResourceId",
                        "_SubscriptionId",
                        "AppRoleName",
                        "Target",
                        "DependencyType",
                        "Success",
                        "SyntheticSource",
                    )
                }
            )
            evidence = _evidence_record(
                pair=pair,
                scope=trusted_scope,
                batch_generation=batch_generation,
                source="azure-monitor:AppDependencies",
                source_system="AppDependencies",
                origin_fingerprint=fingerprint,
                original_source_generation_id=original_generation,
                observed_at=monitor_time,
                expires_at=expires_at,
                supports=bool(
                    generation_binding_verified and fresh and valid_generation
                ),
                uncertainty=(
                    ""
                    if generation_binding_verified and fresh and valid_generation
                    else _reason(
                        fresh=fresh,
                        generation_valid=valid_generation,
                        generation_bound=generation_binding_verified,
                    )
                ),
                lineage={
                    "telemetry_resource_id": emitter_resource,
                    "app_role_name_hash": _fingerprint(row.get("AppRoleName")),
                    "target_binding_hash": _fingerprint(row.get("Target")),
                    "dependency_type": str(row.get("DependencyType") or "")[:64],
                    "success": row.get("Success"),
                    "operation_id_hash": _fingerprint(row.get("OperationId")),
                },
            )
            _add_fact(facts, pair_origins, pair, evidence)
            if not evidence["supports"]:
                uncertainties.add(str(evidence["uncertainty"]))

    if len(facts) > _MAX_PROJECTED_SOURCE_FACTS or len(pair_origins) > _MAX_PROJECTED_SOURCE_FACTS:
        raise ValueError("dependency projection exceeds the bounded source-fact limit")
    evidence_records = sorted(facts.values(), key=lambda item: item["evidence_id"])
    candidate_pairs = []
    for pair in sorted(pair_origins):
        evidence_ids = sorted(pair_origins[pair])
        independent_sources = {
            facts[evidence_id]["source"] for evidence_id in evidence_ids
        }
        if len(independent_sources) < 2:
            uncertainties.add("dependency_pair_single_source_only")
        candidate_pairs.append(
            {
                "pair_id": "|".join(pair),
                "scope": trusted_scope,
                "subject_id": pair[0],
                "subject_type": "Application",
                "predicate": pair[1],
                "object_id": pair[2],
                "object_type": "Application",
                "evidence_ids": evidence_ids,
            }
        )

    return {
        "changed_entities": [
            {
                **dict(entity),
                "scope": trusted_scope,
                "entity_id": _identity(
                    entity.get("resource_id") or entity.get("entity_id")
                ),
            }
            for entity in scoped_entities
            if _identity(entity.get("resource_id") or entity.get("entity_id"))
            not in unverified_applications
        ],
        "candidate_pairs": candidate_pairs,
        "evidence_records": evidence_records,
        "source_generation_id": batch_generation,
        "observed_at": observed_at,
        "freshness": "current",
        "coverage": (
            "complete"
            if monitor_rows is not None
            and generation_binding_verified
            and not uncertainties
            else "degraded"
        ),
        "uncertainties": sorted(uncertainties),
        "source_generations": {
            "inventory": inventory_generation,
            "monitor": monitor_generation,
        },
    }


def _add_fact(
    facts: dict[str, dict[str, Any]],
    pair_origins: dict[tuple[str, str, str], set[str]],
    pair: tuple[str, str, str],
    evidence: dict[str, Any],
) -> None:
    key = (
        evidence["source"],
        evidence["source_generation_id"],
        "|".join(pair),
    )
    evidence_id = "E-" + _fingerprint(key)[:24]
    evidence["evidence_id"] = evidence_id
    evidence["entity_ids"] = [pair[0], pair[2]]
    existing = facts.get(evidence_id)
    if existing is None:
        facts[evidence_id] = evidence
    elif existing["origin_fingerprint"] == evidence["origin_fingerprint"]:
        # Duplicate delivery of an identical source fact is one observation.
        return
    elif (
        (evidence["supports"] and not existing["supports"])
        or (
            evidence["supports"] == existing["supports"]
            and evidence["observed_at"] > existing["observed_at"]
        )
        or (
            evidence["supports"] == existing["supports"]
            and evidence["observed_at"] == existing["observed_at"]
            and evidence["origin_fingerprint"] < existing["origin_fingerprint"]
        )
    ):
        # Same source system is never independent corroboration. Keep only the
        # freshest supported fact for that source/pair, avoiding multiplicity
        # inflation and preserving its exact original fingerprint.
        facts[evidence_id] = evidence
    pair_origins[pair].add(evidence_id)


def _evidence_record(
    *,
    pair: tuple[str, str, str],
    scope: str,
    batch_generation: str,
    source: str,
    source_system: str,
    origin_fingerprint: str,
    original_source_generation_id: str,
    observed_at: datetime,
    expires_at: datetime,
    supports: bool,
    uncertainty: str,
    lineage: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "scope": scope,
        "subject_id": pair[0],
        "subject_type": "Application",
        "predicate": pair[1],
        "object_id": pair[2],
        "object_type": "Application",
        "source": source,
        "source_system": source_system,
        "origin_fingerprint": origin_fingerprint,
        "source_generation_id": batch_generation,
        "original_source_generation_id": original_source_generation_id,
        "observed_at": observed_at.astimezone(UTC).isoformat(),
        "expires_at": expires_at.astimezone(UTC).isoformat(),
        "freshness": "fresh" if supports else "stale_or_unbound",
        "supports": supports,
        "contradicts": False,
        "uncertainty": uncertainty,
        "lineage": dict(lineage),
    }


def _monitor_binding_indexes(
    values: MonitorIdentityBindings | MonitorBindingMap,
    *,
    subscription_id: str,
    monitor_rows: list[Mapping[str, Any]] | None,
    inventory_records: list[Mapping[str, Any]],
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    roles = values.get("roles")
    targets = values.get("targets")
    if isinstance(roles, Mapping) and isinstance(targets, Mapping):
        if set(values) != {"roles", "targets"}:
            raise TypeError("monitor_identity_binding_format_invalid")
        return _bindings(roles), _bindings(targets)
    if any(isinstance(value, Mapping) for value in values.values()):
        raise TypeError("monitor_identity_binding_format_invalid")

    legacy = _binding_sets(values)
    derived = _build_monitor_identity_bindings(
        subscription_id, monitor_rows, inventory_records
    )

    def verified(channel: str) -> dict[str, str | None]:
        other = "targets" if channel == "roles" else "roles"
        retained = {
            label: resource_ids
            for label, resource_ids in derived[channel].items()
            if (
                (existing := legacy.get(label)) is not None
                and existing
                == frozenset(resource_ids) | frozenset(derived[other].get(label, ()))
            )
        }
        return _bindings(retained)

    return verified("roles"), verified("targets")


def _binding_sets(
    values: MonitorBindingMap,
) -> dict[str, frozenset[str] | None]:
    result: dict[str, frozenset[str] | None] = {}
    for raw_label, raw_ids in values.items():
        label = str(raw_label or "").strip().casefold()
        if isinstance(raw_ids, str):
            candidates = [raw_ids]
        elif isinstance(raw_ids, Iterable) and not isinstance(raw_ids, Mapping):
            candidates = list(raw_ids)
        else:
            raise TypeError("monitor_identity_binding_values_invalid")
        if any(not isinstance(value, str) for value in candidates):
            raise TypeError("monitor_identity_binding_values_invalid")
        normalized = frozenset(
            _identity(value) for value in candidates if _identity(value)
        )
        if label:
            if label not in result:
                result[label] = normalized
            elif result[label] != normalized:
                result[label] = None
    return result


def _bindings(values: MonitorBindingMap) -> dict[str, str | None]:
    return {
        label: next(iter(candidates)) if candidates is not None and len(candidates) == 1 else None
        for label, candidates in _binding_sets(values).items()
    }


def _resolve_binding(bindings: Mapping[str, str | None], label: object) -> str:
    value = bindings.get(str(label or "").strip().casefold())
    return value or ""


def _inventory_rows_conflict(
    rows: list[Mapping[str, Any]], generation: str, observed_at: datetime
) -> bool:
    fingerprints = {
        _fingerprint({
            "payload": _inventory_payload(row),
            "source_generation_id": str(
                row.get("source_generation_id") or generation
            ).strip(),
            "observed_at": (
                timestamp.astimezone(UTC).isoformat()
                if (timestamp := _inventory_timestamp(row, observed_at)) is not None
                else None
            ),
        })
        for row in rows
    }
    return len(fingerprints) > 1


def _membership_declaration(
    asset_id: str,
    inventory_by_id: Mapping[str, list[Mapping[str, Any]]],
    unverified_inventory_ids: set[str],
    parent_entities: Mapping[str, list[Mapping[str, Any]]],
    scope: str,
) -> tuple[_TagState, str]:
    rows = inventory_by_id.get(asset_id, [])
    if (
        not rows
        or asset_id in unverified_inventory_ids
        or _resource_id_subscription(asset_id) != _scope_subscription(scope)
    ):
        return "unverified", ""
    declaration = _application_tag_declaration(rows[0], asset_id)
    if declaration[0] != "absent":
        return declaration
    group_id = _group_id(asset_id)
    if not group_id:
        return "unverified", ""
    declaration = _parent_application_declaration(
        parent_entities.get(group_id, []), group_id, scope
    )
    if declaration[0] != "absent":
        return declaration
    subscription_id = f"/subscriptions/{_scope_subscription(scope)}"
    declaration = _parent_application_declaration(
        parent_entities.get(subscription_id, []), subscription_id, scope
    )
    return declaration if declaration[0] == "valid" else ("unverified", "")


def _parent_application_declaration(
    rows: list[Mapping[str, Any]], parent_id: str, scope: str
) -> tuple[_TagState, str]:
    declarations: set[tuple[_TagState, str]] = set()
    for row in rows:
        record_scope = _record_scope(row, scope)
        if record_scope == "foreign":
            continue
        if record_scope == "unverified":
            return "unverified", ""
        lifecycle = _record_lifecycle(row)
        if lifecycle == "retired":
            continue
        if lifecycle != "active":
            return "unverified", ""
        declaration = _application_tag_declaration(
            row, parent_id, require_payload_id=True
        )
        if declaration[0] == "unverified":
            return declaration
        declarations.add(declaration)
    if len(declarations) != 1:
        return "unverified", ""
    return next(iter(declarations))


def _application_tag_declaration(
    row: Mapping[str, Any], resource_id: str, *, require_payload_id: bool = False
) -> tuple[_TagState, str]:
    payload = row.get("payload_json", row.get("payload", row))
    if isinstance(payload, str):
        try:
            payload = json.loads(payload, object_pairs_hook=_unique_json_object)
        except (TypeError, ValueError):
            return "unverified", ""
    if not isinstance(payload, Mapping):
        return "unverified", ""
    payload_id = payload.get("id")
    if (
        (require_payload_id and not payload_id)
        or (payload_id is not None and _identity(payload_id) != resource_id)
    ):
        return "unverified", ""
    tag_fields = [
        value for key, value in payload.items() if str(key).casefold() == "tags"
    ]
    if not tag_fields:
        return "absent", ""
    if any(value != tag_fields[0] for value in tag_fields[1:]):
        return "unverified", ""
    tags = tag_fields[0]
    if tags is None:
        return "absent", ""
    if not isinstance(tags, Mapping):
        return "unverified", ""
    names: set[str] = set()
    for key, value in tags.items():
        if str(key).casefold() not in {"appname", "application"}:
            continue
        if not isinstance(value, str) or not (name := _normalize_tag_value(value)):
            return "unverified", ""
        names.add(name)
    if not names:
        return "absent", ""
    if len(names) != 1:
        return "unverified", ""
    return "valid", next(iter(names))


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _inventory_payload(row: Mapping[str, Any]) -> Mapping[str, Any]:
    value = row.get("payload_json", row.get("payload", row))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, Mapping) else {}


def _tags(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    value = payload.get("tags") or payload.get("Tags") or {}
    return value if isinstance(value, Mapping) else {}


def _inventory_timestamp(row: Mapping[str, Any], default: datetime) -> datetime | None:
    value = row.get("observed_at")
    if value is None or value == "":
        value = row.get("timestamp")
    return _timestamp(value, default)


def _timestamp(value: object, default: datetime | None) -> datetime | None:
    if value is None or value == "":
        return default
    if not isinstance(value, (str, datetime)):
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return parsed


def _expiry(timestamp: datetime | None, max_age: timedelta) -> datetime | None:
    if timestamp is None:
        return None
    try:
        expires_at = timestamp + max_age
        expires_at.astimezone(UTC)
    except OverflowError:
        return None
    return expires_at


def _fresh(
    observed_at: datetime | None, now: datetime, max_age: timedelta
) -> bool:
    if observed_at is None:
        return False
    age = now.astimezone(UTC) - observed_at.astimezone(UTC)
    return timedelta(0) <= age <= max_age


def _reason(
    *, fresh: bool, generation_valid: bool, generation_bound: bool
) -> str:
    if not fresh:
        return "source_observation_stale_or_timestamp_invalid"
    if not generation_valid:
        return "source_generation_mismatch"
    if not generation_bound:
        return "source_generation_binding_unverified"
    return ""


def _synthetic(value: str | None) -> bool:
    return bool(value and value.strip())


def _record_scope(
    row: Mapping[str, Any], scope: str
) -> Literal["current", "foreign", "unverified"]:
    expected_parts = [
        part.strip().casefold()
        for part in scope.replace(":", "/").split("/")
    ]
    if len(expected_parts) < 2 or not all(expected_parts):
        return "unverified"
    declared_scope = row.get("scope")
    declared_parts = expected_parts
    if declared_scope is not None:
        if not isinstance(declared_scope, str) or not declared_scope.strip():
            return "unverified"
        declared_parts = [
            part.strip().casefold()
            for part in declared_scope.replace(":", "/").split("/")
        ]
        if len(declared_parts) < 2 or not all(declared_parts):
            return "unverified"
    present = set()
    values = []
    for field, declared in (
        ("tenant_id", declared_parts[0]),
        ("subscription_id", declared_parts[1]),
    ):
        if field not in row:
            continue
        value = row[field]
        if not isinstance(value, str) or not value.strip():
            return "unverified"
        value = value.strip().casefold()
        if declared_scope is not None and value != declared:
            return "unverified"
        present.add(field)
        values.append(value)
    if declared_scope is None and present != {"tenant_id", "subscription_id"}:
        return "unverified"
    if declared_scope is not None:
        if declared_parts[:2] != expected_parts[:2]:
            return "foreign"
        if declared_scope.strip().casefold() == scope.strip().casefold():
            return "current"
        separators = tuple(char for char in declared_scope if char in ":/")
        expected_separators = tuple(char for char in scope if char in ":/")
        if (
            len(declared_parts) == len(expected_parts)
            and separators == expected_separators
            and declared_parts != expected_parts
        ):
            return "foreign"
        return "unverified"
    if values != expected_parts[:2]:
        return "foreign"
    return "current"


def _record_lifecycle(
    row: Mapping[str, Any],
) -> Literal["active", "retired", "unverified"]:
    status = row.get("lifecycle_status")
    retired_at = row.get("retired_at")
    if status == "active" and retired_at == "":
        return "active"
    if status == "retired" and isinstance(retired_at, str) and retired_at.strip():
        return "retired"
    return "unverified"


def _subscription_in_scope(scope: str, subscription_id: str) -> bool:
    normalized = scope.casefold()
    return any(
        part.strip().casefold() == subscription_id
        for part in normalized.replace(":", "/").split("/")
    )


def _inventory_resource_in_scope(
    resource_id: str, row: Mapping[str, Any], scope: str
) -> bool:
    scope_parts = [
        part.strip().casefold()
        for part in scope.replace(":", "/").split("/")
        if part.strip()
    ]
    expected_tenant = scope_parts[0] if scope_parts else ""
    expected_subscription = scope_parts[1] if len(scope_parts) > 1 else ""
    supplied_subscription = ""
    for fields, expected in (
        (("tenant_id", "tenantId"), expected_tenant),
        (("subscription_id", "subscriptionId"), expected_subscription),
    ):
        for field in fields:
            if field not in row:
                continue
            value = row[field]
            if not isinstance(value, str):
                return False
            normalized = value.strip().casefold()
            if normalized and normalized != expected:
                return False
            if field in {"subscription_id", "subscriptionId"} and normalized:
                supplied_subscription = normalized
    segments = [part for part in resource_id.split("/") if part]
    lowered = [part.casefold() for part in segments]
    if "subscriptions" in lowered:
        index = lowered.index("subscriptions")
        return (
            index + 1 < len(segments)
            and segments[index + 1].casefold() == expected_subscription
        )
    return bool(supplied_subscription and supplied_subscription == expected_subscription)


def _scope_subscription(scope: str) -> str:
    parts = [part.strip().casefold() for part in scope.replace(":", "/").split("/")]
    return parts[1] if len(parts) > 1 else ""


def _resource_id_subscription(resource_id: str) -> str:
    parts = [part for part in resource_id.split("/") if part]
    return parts[1] if len(parts) > 1 and parts[0] == "subscriptions" else ""


def _identity(value: object) -> str:
    return str(value or "").strip().casefold()


def _required(value: object, name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{name} must not be empty")
    return normalized


def _aware(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _fingerprint(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode()
    ).hexdigest()


__all__ = ["project_application_dependency_evidence"]
