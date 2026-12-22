from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from onboarding.defender_normalize import (
    is_container_image_assessment,
    normalize_assessment,
    normalize_container_image_exposure,
    normalize_container_image_products,
    normalize_container_image_resolutions,
)
from onboarding.graph_normalize import Normalizer

OBSERVED = "2026-09-02T00:00:00Z"
DIGEST_A = f"sha256:{'a' * 64}"
DIGEST_B = f"sha256:{'b' * 64}"
REGISTRY = (
    "/subscriptions/sub1/resourceGroups/rg1/providers/Microsoft.ContainerRegistry"
    "/registries/acr1"
)
IMAGE = f"{REGISTRY}/securityentitydata/repositories-api-images-sha256:abc123"


def _image_row(package: str, severities: list[str], cves: list[str]) -> dict:
    return {
        "id": f"{IMAGE}/providers/Microsoft.Security/assessments/{package}",
        "name": package,
        "subscriptionId": "sub1",
        "properties": {
            "displayName": f"Update {package}",
            "resourceAdditionalData": json.dumps(
                {
                    "RepositoryDetails": {
                        "RepositoryName": "api",
                        "RegistryHost": "acr1.azurecr.io",
                    },
                    "ImageUri": "acr1.azurecr.io/api@sha256:abc123",
                    "Digest": "sha256:abc123",
                    "Tags": ["v1"],
                    "LastPushedToRegistryUTC": "09/01/2026 16:19:54",
                }
            ),
            "resourceDetails": {
                "ResourceProvider": "acr",
                "ResourceType": ".containerimage",
                "Id": IMAGE,
            },
            "status": {"code": "Unhealthy"},
            "additionalData": {
                "SoftwareName": package,
                "CvesDetails": json.dumps(
                    [
                        {"CveId": cve, "Severity": sev}
                        for cve, sev in zip(cves, severities, strict=True)
                    ]
                ),
            },
        },
    }


def _granular_image_row(
    package: str,
    severities: list[str],
    cves: list[str],
    *,
    digest: str = DIGEST_A,
    tags: list[str] | None = None,
) -> dict:
    row = _image_row(package, severities, cves)
    details = json.loads(row["properties"]["resourceAdditionalData"])
    details.update(
        {
            "Digest": digest,
            "ImageUri": f"acr1.azurecr.io/api@{digest}",
            "Tags": list(tags or ["v1"]),
        }
    )
    row["properties"]["resourceAdditionalData"] = json.dumps(details)
    row["properties"]["timeGenerated"] = OBSERVED
    row["tenantId"] = "tenant1"
    return row


def _vm_row() -> dict:
    return {
        "id": "/subscriptions/sub1/.../providers/Microsoft.Security/assessments/vm-a",
        "name": "vm-a",
        "subscriptionId": "sub1",
        "properties": {
            "displayName": "Machines should have vulnerability findings resolved",
            "resourceDetails": {
                "ResourceProvider": "Azure",
                "ResourceType": "virtualMachine",
                "Id": "/subscriptions/sub1/resourceGroups/rg1/providers/Microsoft.Compute/virtualMachines/vm1",
            },
            "status": {"code": "Unhealthy", "severity": "High"},
        },
    }


def test_container_image_assessments_are_classified() -> None:
    assert is_container_image_assessment(_image_row("openssl", ["High"], ["CVE-2026-1001"]))
    assert not is_container_image_assessment(_vm_row())


def test_rollup_collapses_packages_into_one_entity_per_image() -> None:
    rows = [
        _image_row("openssl", ["Critical", "Low"], ["CVE-2026-1001", "CVE-2026-1002"]),
        _image_row("pip", ["Medium"], ["CVE-2026-1003"]),
        _image_row("tar", ["High"], ["CVE-2026-1001"]),
    ]

    entities = normalize_container_image_exposure(rows, OBSERVED)

    assert len(entities) == 1
    entity = entities[0]
    assert entity["entityType"] == "ContainerImageExposure"
    assert entity["id"] == IMAGE.casefold()
    assert entity["vulnerablePackageCount"] == 3
    # CVE-2026-1001 appears in two packages but is only counted once.
    assert entity["cveCount"] == 3
    assert entity["severity"] == "Critical"
    assert entity["criticalCount"] == 1
    assert entity["highCount"] == 1
    assert entity["repository"] == "api"
    assert entity["registryHost"] == "acr1.azurecr.io"
    assert entity["imageDigest"] == "sha256:abc123"
    assert entity["imageTags"] == ["v1"]
    assert entity["registryResourceId"] == REGISTRY.casefold()


def test_granular_container_products_preserve_tag_aliases_and_per_cve_evidence() -> None:
    rows = [
        _granular_image_row(
            "openssl",
            ["Critical", "Low"],
            ["CVE-2026-1001", "CVE-2026-1002"],
            tags=["latest", "v1"],
        ),
        _granular_image_row(
            "pip",
            ["Medium"],
            ["CVE-2026-1003"],
            tags=["v1"],
        ),
    ]

    products = normalize_container_image_products(rows, OBSERVED)

    assert len(products.registries) == 1
    assert len(products.logical_images) == 1
    assert len(products.digests) == 1
    assert len(products.vulnerability_observations) == 3
    registry = products.registries[0]
    logical_image = products.logical_images[0]
    digest = products.digests[0]
    assert registry["registryResourceId"] == REGISTRY.casefold()
    assert logical_image["logicalImageId"].startswith("logical-image:v1:")
    assert logical_image["imageTags"] == ["latest", "v1"]
    assert digest["imageDigestId"].startswith("image-digest:v1:")
    assert digest["imageDigest"] == DIGEST_A
    assert digest["logicalImageIds"] == [logical_image["logicalImageId"]]
    assert {
        observation["cveId"]
        for observation in products.vulnerability_observations
    } == {"CVE-2026-1001", "CVE-2026-1002", "CVE-2026-1003"}
    assert all(
        observation["targetKind"] == "container_image"
        and observation["imageDigestId"] == digest["imageDigestId"]
        and observation["providerEventTime"] == OBSERVED
        and observation["sourceEventId"]
        and observation["provenance"]
        for observation in products.vulnerability_observations
    )

    moved = normalize_container_image_products(
        [
            _granular_image_row(
                "openssl",
                ["Critical"],
                ["CVE-2026-1001"],
                tags=["v2"],
            )
        ],
        OBSERVED,
    )
    assert moved.logical_images[0]["logicalImageId"] == logical_image["logicalImageId"]
    assert moved.digests[0]["imageDigestId"] == digest["imageDigestId"]
    matching = next(
        row
        for row in products.vulnerability_observations
        if row["cveId"] == "CVE-2026-1001"
    )
    assert (
        moved.vulnerability_observations[0]["vulnerabilityObservationId"]
        == matching["vulnerabilityObservationId"]
    )
    assert moved.logical_images[0]["imageTags"] == ["v2"]


def test_granular_container_products_reject_conflicting_source_digest_evidence() -> None:
    first = _granular_image_row(
        "openssl",
        ["Critical"],
        ["CVE-2026-1001"],
        digest=DIGEST_A,
    )
    conflicting = _granular_image_row(
        "openssl",
        ["Critical"],
        ["CVE-2026-1001"],
        digest=DIGEST_B,
    )

    with pytest.raises(ValueError, match="conflicting digest"):
        normalize_container_image_products([first, conflicting], OBSERVED)


def test_changed_vulnerability_detail_creates_new_immutable_observation() -> None:
    unknown = _granular_image_row(
        "openssl",
        ["Unknown"],
        ["CVE-2026-1001"],
    )
    enriched = _granular_image_row(
        "openssl",
        ["Medium"],
        ["CVE-2026-1001"],
    )

    products = normalize_container_image_products(
        [unknown, enriched],
        OBSERVED,
    )

    assert len(products.vulnerability_observations) == 2
    assert {
        row["identityVersion"]
        for row in products.vulnerability_observations
    } == {"2"}
    assert len(
        {
            row["vulnerabilityObservationId"]
            for row in products.vulnerability_observations
        }
    ) == 2
    assert {
        row["severity"]
        for row in products.vulnerability_observations
    } == {"Unknown", "Medium"}


def test_healthy_images_are_dropped() -> None:
    row = _image_row("openssl", ["High"], ["CVE-2026-1001"])
    row["properties"]["status"] = {"code": "Healthy"}

    assert normalize_container_image_exposure([row], OBSERVED) == []


def test_malformed_additional_data_does_not_raise() -> None:
    row = _image_row("openssl", ["High"], ["CVE-2026-1001"])
    row["properties"]["resourceAdditionalData"] = "not-json"
    row["properties"]["additionalData"]["CvesDetails"] = "{broken"

    entities = normalize_container_image_exposure([row], OBSERVED)

    assert len(entities) == 1
    assert entities[0]["cveCount"] == 0
    assert entities[0]["repository"] == ""


def test_normalizer_routes_image_rows_away_from_defender_assessments() -> None:
    payload = {
        # Dangling edges are pruned, so the registry must exist as a resource
        # for the exposure -> registry edge to survive.
        "resources": [
            {
                "id": REGISTRY,
                "name": "acr1",
                "type": "Microsoft.ContainerRegistry/registries",
                "location": "australiaeast",
                "subscriptionId": "sub1",
                "resourceGroup": "rg1",
                "tenantId": "tenant1",
            }
        ],
        "defender_assessments": [
            _image_row("openssl", ["Critical"], ["CVE-2026-1001"]),
            _image_row("pip", ["Low"], ["CVE-2026-1002"]),
            _vm_row(),
        ],
    }

    graph = Normalizer().normalize(payload, datetime(2026, 9, 2, tzinfo=UTC))

    # Only the VM finding survives as a per-row assessment.
    assert len(graph.entities["DefenderAssessment"]) == 1
    assert len(graph.entities["ContainerImageExposure"]) == 1

    exposure = graph.entities["ContainerImageExposure"][0]
    edges = [
        edge
        for edge in graph.relationships
        if edge["subjectId"] == exposure["id"] and edge["predicate"] == "impacts"
    ]
    assert len(edges) == 1
    assert edges[0]["objectId"] == REGISTRY.casefold()


def test_normalizer_and_mapper_dual_write_granular_container_products(
    tmp_path: Path,
) -> None:
    from fabric.dataset_mapper import InventoryDatasetMapper
    from fabric.schema_registry import schema_for
    from onboarding.ingestion_storage import DatasetStore

    payload = {
        "resources": [
            {
                "id": REGISTRY,
                "name": "acr1",
                "type": "Microsoft.ContainerRegistry/registries",
                "location": "australiaeast",
                "subscriptionId": "sub1",
                "resourceGroup": "rg1",
                "tenantId": "tenant1",
            }
        ],
        "defender_assessments": [
            _granular_image_row(
                "openssl",
                ["Critical", "Low"],
                ["CVE-2026-1001", "CVE-2026-1002"],
            ),
        ],
    }
    graph = Normalizer(
        {"connection_id": "connection-1"}
    ).normalize(
        payload,
        datetime(2026, 9, 2, tzinfo=UTC),
        run_id="generation-1",
    )

    assert len(graph.entities["ContainerImageExposure"]) == 1
    assert len(graph.entities["LogicalImage"]) == 1
    assert len(graph.entities["ImageDigest"]) == 1
    assert len(graph.entities["VulnerabilityObservation"]) == 2

    store = DatasetStore(tmp_path)
    store.publish(
        graph,
        payload,
        {
            "runId": "generation-1",
            "startedAt": OBSERVED,
            "status": "completed",
        },
    )
    snapshot = store.current_generation()
    assert snapshot is not None
    datasets = InventoryDatasetMapper().load(snapshot, "fabric-run-1")

    registry = datasets["silver_container_registries"][0]
    logical_image = datasets["silver_container_logical_images"][0]
    digest = datasets["silver_container_image_digests"][0]
    observations = datasets["silver_container_vulnerability_observations"]
    assert registry["registry_id"] == logical_image["registry_id"]
    assert logical_image["logical_image_id"] in digest["logical_image_ids"]
    assert {row["cve_id"] for row in observations} == {
        "CVE-2026-1001",
        "CVE-2026-1002",
    }
    assert all(
        row["target_kind"] == "container_image"
        and row["image_digest_id"] == digest["image_digest_id"]
        and row["connection_id"] == "connection-1"
        and json.loads(row["provenance_json"])["source_event_id"]
        for row in observations
    )
    assert datasets["silver_container_image_exposure"], (
        "aggregate dual-write must remain available for rollback"
    )
    edge_table = "ontology_rel_exposes_container_image_exposure_container_registry"
    edges = datasets[edge_table]
    assert len(edges) == 1
    assert edges[0]["subject_id"] == (
        datasets["ontology_container_image_exposure_entities"][0]["resource_id"]
    )
    assert edges[0]["object_id"] == REGISTRY.casefold()
    assert edges[0] in datasets["ontology_relationships"]
    assert {"subject_id", "object_id"} <= set(schema_for(edge_table).names)

    expected_fields = {
        "silver_container_registries": {"registry_id", "registry_resource_id"},
        "silver_container_logical_images": {
            "logical_image_id",
            "registry_id",
            "image_tags",
        },
        "silver_container_image_digests": {
            "image_digest_id",
            "image_digest",
            "logical_image_ids",
        },
        "silver_container_vulnerability_observations": {
            "vulnerability_observation_id",
            "image_digest_id",
            "target_kind",
            "cve_id",
            "source_event_id",
            "provider_event_time",
            "provenance_json",
        },
    }
    for table_name, fields in expected_fields.items():
        assert fields <= set(schema_for(table_name).names)

    remapped = InventoryDatasetMapper().load(snapshot, "fabric-run-2")
    replay_edges = remapped[edge_table]
    assert len(replay_edges) == 1
    assert replay_edges[0]["resource_id"] == edges[0]["resource_id"]
    assert replay_edges[0]["change_version"] == edges[0]["change_version"]
    assert (
        remapped["silver_container_vulnerability_observations"]
        == observations
    ), "immutable provider observations must not change across Fabric retries"

    approval = schema_for("silver_remediation_approval_policies")
    assert approval.field("role_ids_json").nullable is True


def test_vm_assessment_still_normalizes() -> None:
    entity = normalize_assessment(_vm_row(), OBSERVED)

    assert entity is not None
    assert entity["entityType"] == "DefenderAssessment"
    assert entity["severity"] == "High"


def test_assessment_severity_reads_metadata() -> None:
    """Defender publishes assessment severity under properties.metadata.severity."""

    row = {
        "id": "/subscriptions/s/providers/microsoft.security/assessments/a1",
        "name": "a1",
        "properties": {
            "displayName": "Machines should have vulnerabilities resolved",
            "metadata": {"severity": "Medium"},
            "status": {"code": "Unhealthy"},
            "resourceDetails": {
                "ResourceProvider": "hybridcompute",
                "ResourceType": "machines",
                "Id": "/subscriptions/s/providers/microsoft.hybridcompute/machines/VM1",
            },
        },
    }

    entity = normalize_assessment(row, "2026-09-01T00:00:00Z")

    assert entity is not None
    assert entity["severity"] == "Medium"


def test_assessment_severity_defaults_to_unknown_without_source() -> None:
    row = {
        "id": "/subscriptions/s/providers/microsoft.security/assessments/a2",
        "name": "a2",
        "properties": {
            "status": {"code": "Unhealthy"},
            "resourceDetails": {
                "ResourceProvider": "hybridcompute",
                "ResourceType": "machines",
                "Id": "/subscriptions/s/providers/microsoft.hybridcompute/machines/VM1",
            },
        },
    }

    entity = normalize_assessment(row, "2026-09-01T00:00:00Z")

    assert entity is not None
    assert entity["severity"] == "Unknown"


def test_mapper_flattens_container_image_exposure_entity() -> None:
    from fabric.dataset_mapper import _container_image_exposure_row

    entity = {
        "id": IMAGE,
        "name": "repo/img@sha256:abcdef",
        "entityType": "ContainerImageExposure",
        "targetResourceId": REGISTRY,
        "registryResourceId": REGISTRY,
        "registryHost": "acr1.azurecr.io",
        "repository": "repo/img",
        "imageDigest": "sha256:abc123",
        "imageTags": ["latest"],
        "imageUri": "acr1.azurecr.io/repo/img:latest",
        "lastPushedAt": "2026-08-01T00:00:00Z",
        "status": "Unhealthy",
        "severity": "Critical",
        "criticalCount": 3,
        "highCount": 2,
        "vulnerablePackageCount": 5,
        "cveCount": 8,
        "cveIds": ["CVE-2024-0001"],
        "vulnerablePackages": ["openssl"],
        "recommendation": "Rebuild image",
        "lastAssessedAt": OBSERVED,
        "resourceType": "Microsoft.ContainerRegistry/registries/images",
    }

    row = _container_image_exposure_row(entity, "run-1")

    assert row["entity_type"] == "ContainerImageExposure"
    assert row["target_resource_id"] == REGISTRY.casefold()
    assert row["registry_resource_id"] == REGISTRY.casefold()
    assert row["registry_host"] == "acr1.azurecr.io"
    assert row["repository"] == "repo/img"
    assert row["critical_count"] == 3
    assert row["cve_count"] == 8
    assert row["cve_ids"] == ["CVE-2024-0001"]
    assert row["vulnerable_packages"] == ["openssl"]


def test_service_surfaces_container_image_exposures_and_overview_counts() -> None:
    from api.scope import Scope
    from intelligence.vulnerability.service import VulnerabilityIntelligenceService

    rows = [
        {
            "id": "img1",
            "server_id": REGISTRY,
            "target_resource_id": REGISTRY,
            "registry_resource_id": REGISTRY,
            "registry_host": "acr1.azurecr.io",
            "repository": "repo/img",
            "image_digest": "sha256:abc123",
            "image_tags": ["latest"],
            "image_uri": "acr1.azurecr.io/repo/img:latest",
            "last_pushed_at": "2026-08-01T00:00:00Z",
            "status": "Unhealthy",
            "severity": "Critical",
            "critical_count": 3,
            "high_count": 2,
            "vulnerable_package_count": 5,
            "cve_count": 8,
            "cve_ids": ["CVE-2024-0001"],
            "vulnerable_packages": ["openssl"],
            "recommendation": "Rebuild image",
            "last_assessed_at": OBSERVED,
            "subscription_id": "sub1",
        }
    ]

    service = VulnerabilityIntelligenceService.from_rows(container_image_exposures=rows)
    scope = Scope()

    exposures = service.container_image_exposures(scope)
    assert len(exposures) == 1
    assert exposures[0]["repository"] == "repo/img"

    overview = service.defender_overview(scope)
    assert overview["vulnerable_container_image_count"] == 1
    assert overview["container_image_cve_count"] == 8


def _defender_image_row(
    *,
    digest: str = DIGEST_A,
    observed_at: str = OBSERVED,
) -> dict[str, Any]:
    return {
        "id": "defender-subassessment-1",
        "tenantId": "tenant1",
        "subscriptionId": "sub1",
        "properties": {
            "timeGenerated": observed_at,
            "additionalData": {
                "imageDigest": digest,
                "repository": "acr1.azurecr.io/api",
                "tag": "v1",
            },
        },
    }


def _defender_assessment_image_row(
    *,
    digest: str = DIGEST_A,
    provider_event_time: str | None = OBSERVED,
) -> dict[str, Any]:
    status: dict[str, Any] = {"code": "Unhealthy"}
    if provider_event_time is not None:
        status["statusChangeDate"] = provider_event_time
    return {
        "id": "defender-assessment-1",
        "tenantId": "tenant1",
        "subscriptionId": "sub1",
        "properties": {
            "status": status,
            "resourceDetails": {
                "ResourceProvider": "acr",
                "ResourceType": ".containerimage",
                "Id": IMAGE,
            },
            "resourceAdditionalData": {
                "Digest": digest,
                "RepositoryDetails": {
                    "RepositoryName": "api",
                    "RegistryHost": "acr1.azurecr.io",
                },
                "Tags": ["v1"],
            },
        },
    }


def _workload_rows(
    *,
    digest: str = DIGEST_A,
    observed_at: str = OBSERVED,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    pods = [
        {
            "TimeGenerated": observed_at,
            "ClusterId": "/subscriptions/sub1/resourceGroups/rg1/providers/Microsoft.ContainerService/managedClusters/aks1",
            "Namespace": "payments",
            "ControllerKind": "Deployment",
            "ControllerName": "api",
            "Name": "api-7d9f",
            "PodUid": "pod-1",
            "ContainerID": "containerd://container-1",
            "ContainerName": "api",
            "_SubscriptionId": "sub1",
        }
    ]
    containers = [
        {
            "TimeGenerated": observed_at,
            "ContainerID": "containerd://container-1",
            "Image": "acr1.azurecr.io/api:v1",
            "ImageID": f"docker-pullable://acr1.azurecr.io/api@{digest}",
            "Repository": "acr1.azurecr.io/api",
            "Name": "api",
            "_SubscriptionId": "sub1",
        }
    ]
    images = [
        {
            "TimeGenerated": observed_at,
            "ImageID": f"acr1.azurecr.io/api@{digest}",
            "Repository": "acr1.azurecr.io/api",
            "Tag": "v1",
            "_SubscriptionId": "sub1",
        }
    ]
    return pods, containers, images


def _scope_projection(
    pods: list[dict[str, Any]],
    containers: list[dict[str, Any]],
    images: list[dict[str, Any]],
    *,
    subscriptions: tuple[str, ...] = ("sub1",),
    workspace_subscription: str = "sub1",
    previous=None,
):
    from intelligence.vulnerability.workload_inventory import (
        acquire_workload_inventory,
        activate_workload_partitions,
    )

    class Logs:
        def query_kube_pod_inventory(self, workspace_id):
            return pods

        def query_container_inventory(self, workspace_id):
            return containers

        def query_container_image_inventory(self, workspace_id):
            return images

    outcomes = acquire_workload_inventory(
        logs_client=Logs(),
        connection_id="connection-1",
        discovered_workspaces=[
            {"workspaceId": "workspace-1", "subscriptionId": workspace_subscription}
        ],
        subscriptions=subscriptions,
        tenant_id="tenant1",
        clock=lambda: datetime(2026, 9, 2, tzinfo=UTC),
    )
    return activate_workload_partitions(
        outcomes=outcomes,
        defender_rows=[_defender_image_row()],
        attempted_generation="generation-2",
        completed_at=OBSERVED,
        previous_observations=previous.observations if previous else (),
        previous_deployments=previous.deployments if previous else (),
        previous_checkpoints=previous.checkpoints if previous else (),
    )


def test_workload_scope_filters_foreign_rows_without_losing_in_scope_evidence() -> None:
    pods, containers, images = _workload_rows()
    foreign_pod = {
        **pods[0],
        "ClusterId": pods[0]["ClusterId"].replace("/sub1/", "/sub2/"),
        "ContainerID": "containerd://foreign",
        "PodUid": "foreign-pod",
        "_SubscriptionId": "sub2",
    }
    foreign_container = {
        **containers[0],
        "ContainerID": "containerd://foreign",
        "_SubscriptionId": "sub2",
    }
    foreign_image = {**images[0], "_SubscriptionId": "sub2"}

    result = _scope_projection(
        [pods[0], foreign_pod],
        [containers[0], foreign_container],
        [images[0], foreign_image],
    )

    assert len(result.deployments) == 1
    assert result.deployments[0]["pod_uid"] == "pod-1"
    assert all(row["subscription_id"] == "sub1" for row in result.observations)
    assert "foreign-pod" not in repr(result)
    assert {row["status"] for row in result.checkpoints} == {"complete"}
    assert result.unknown_reasons == ()


@pytest.mark.parametrize(
    ("family", "row_index"),
    [
        ("kube_pod_inventory", 0),
        ("container_inventory", 1),
        ("container_image_inventory", 2),
    ],
)
@pytest.mark.parametrize("with_previous", [False, True])
def test_unbound_workload_rows_keep_verified_and_prior_evidence(
    family: str, row_index: int, with_previous: bool
) -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    old_pods, old_containers, old_images = _workload_rows()
    previous = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=old_pods,
        container_rows=old_containers,
        image_rows=old_images,
        attempted_generation="generation-1",
        completed_at=OBSERVED,
    )
    pods, containers, images = _workload_rows()
    pods[0].update({"PodUid": "pod-2", "ContainerID": "containerd://container-2"})
    containers[0]["ContainerID"] = "containerd://container-2"
    rows = (pods, containers, images)
    unbound = {**rows[row_index][0], "_SubscriptionId": None, "Name": "private-unbound"}
    if row_index == 0:
        unbound["ClusterId"] = ""
    rows[row_index].append(unbound)

    result = _scope_projection(
        pods, containers, images, previous=previous if with_previous else None
    )

    assert {row["pod_uid"] for row in result.deployments} == (
        {"pod-1", "pod-2"} if with_previous else {"pod-2"}
    )
    if with_previous:
        old = next(row for row in result.deployments if row["pod_uid"] == "pod-1")
        assert old["carried_forward"] is True
        assert old["effective_generation"] == "generation-1"
    new = next(row for row in result.deployments if row["pod_uid"] == "pod-2")
    assert new["carried_forward"] is False
    assert new["effective_generation"] == "generation-2"
    checkpoint = next(row for row in result.checkpoints if row["source_family"] == family)
    assert checkpoint["status"] == "partial"
    assert "unverified_workload_scope" in result.unknown_reasons
    assert "private-unbound" not in repr(result)
    observation_ids = {row["observation_id"] for row in result.observations}
    for deployment in result.deployments:
        provenance = json.loads(deployment["provenance_json"])
        assert {
            provenance["pod_observation_id"],
            provenance["container_observation_id"],
            provenance["image_observation_id"],
        } <= observation_ids


def test_conflicting_pod_subscription_is_uncertain_not_foreign_or_complete() -> None:
    pods, containers, images = _workload_rows()
    pods[0]["ClusterId"] = pods[0]["ClusterId"].replace("/sub1/", "/sub2/")

    result = _scope_projection(pods, containers, images)

    assert result.deployments == ()
    assert next(
        row for row in result.checkpoints if row["source_family"] == "kube_pod_inventory"
    )["status"] == "partial"
    assert "unverified_workload_scope" in result.unknown_reasons


def test_cross_subscription_workspace_keeps_resource_scope() -> None:
    pods, containers, images = _workload_rows()
    pods[0]["_SubscriptionId"] = None

    result = _scope_projection(
        pods, containers, images,
        subscriptions=("sub1", "sub2"),
        workspace_subscription="sub2",
    )

    assert len(result.deployments) == 1
    assert result.deployments[0]["subscription_id"] == "sub1"
    assert {row["subscription_id"] for row in result.observations} == {"sub1"}
    assert {row["subscription_id"] for row in result.checkpoints} == {"sub2"}
    assert result.unknown_reasons == ()


def test_in_scope_subscriptions_cannot_cross_join_runtime_evidence() -> None:
    pods, containers, images = _workload_rows()
    containers[0]["_SubscriptionId"] = "sub2"
    images[0]["_SubscriptionId"] = "sub2"

    result = _scope_projection(pods, containers, images, subscriptions=("sub1", "sub2"))

    assert result.deployments == ()
    assert result.unknown_reasons


def test_container_exposure_digest_joins_respect_subscription_scope() -> None:
    from intelligence.vulnerability.exposure_projection import (
        project_granular_container_exposure,
    )

    products = {
        "silver_container_image_digests": [
            {"image_digest_id": f"digest-{sub}", "image_digest": DIGEST_A,
             "tenant_id": "tenant1", "subscription_id": sub}
            for sub in ("sub1", "sub2")
        ],
        "silver_container_vulnerability_observations": [
            {"target_kind": "container_image", "image_digest_id": f"digest-{sub}",
             "image_digest": DIGEST_A, "tenant_id": "tenant1", "subscription_id": sub,
             "cve_id": "CVE-2026-1001"}
            for sub in ("sub1", "sub2")
        ],
        "silver_workload_deployments": [
            {"deployment_id": "deployment-sub2", "image_digest": DIGEST_A,
             "tenant_id": "tenant1", "subscription_id": "sub2",
             "effective_generation": "generation-2"}
        ],
        "metadata_workload_source_checkpoints": [],
    }

    result = project_granular_container_exposure(products)
    by_subscription = {row["subscription_id"]: row for row in result.findings}

    assert by_subscription["sub1"]["workload_ids"] == []
    assert by_subscription["sub2"]["workload_ids"] == ["deployment-sub2"]

    products["silver_workload_deployments"][0]["carried_forward"] = True
    result = project_granular_container_exposure(products)
    by_subscription = {row["subscription_id"]: row for row in result.findings}

    assert by_subscription["sub1"]["unknown_reason_counts"] == {
        "source_unavailable": 1
    }
    assert by_subscription["sub2"]["deployment_state"] == "unknown"
    assert by_subscription["sub2"]["workload_ids"] == []
    assert by_subscription["sub2"]["unknown_reason_counts"] == {
        "source_unavailable": 1,
        "stale_workload_evidence": 1,
    }

    products["silver_workload_deployments"][0]["carried_forward"] = "true"
    with pytest.raises(TypeError, match="carried_forward must be boolean"):
        project_granular_container_exposure(products)


@pytest.mark.parametrize(
    "reason_counts",
    ['{"unverified": true}', '{"unverified": -1}', '{"unverified": 1.5}', '{"": 1}'],
)
def test_container_projection_rejects_invalid_checkpoint_counts(
    reason_counts: str,
) -> None:
    from intelligence.vulnerability.exposure_projection import (
        project_granular_container_exposure,
    )

    with pytest.raises(ValueError, match="coverage reason counts are invalid"):
        project_granular_container_exposure({
            "metadata_workload_source_checkpoints": [
                {"unknown_reason_counts_json": reason_counts}
            ]
        })


def test_ingestion_reuses_only_verified_workloads_during_repeated_partial_scope(
    tmp_path: Path,
) -> None:
    from onboarding.config import ConnectorConfig
    from onboarding.ingestion_service import IngestionService

    class Source:
        def fetch(self, specs, subscription_ids):
            return {
                spec.name: (
                    [{"id": "/subscriptions/sub1/workspaces/a",
                      "workspaceId": "workspace-1", "subscriptionId": "sub1"}]
                    if spec.name == "inventory_log_analytics_workspaces"
                    else [_defender_image_row()]
                    if spec.name == "defender_subassessments"
                    else []
                )
                for spec in specs
            }

    class Logs:
        def __init__(self) -> None:
            self.pods, self.containers, self.images = _workload_rows()

        def query_kube_pod_inventory(self, workspace_id):
            return self.pods

        def query_container_inventory(self, workspace_id):
            return self.containers

        def query_container_image_inventory(self, workspace_id):
            return self.images

    logs = Logs()
    service = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=("sub1",),
            tenant_id="tenant1",
            connection_context={"connection_id": "connection-1"},
            cost_management_enabled=False,
        ),
        source=Source(),
        logs_client=logs,
        clock=lambda: datetime(2026, 9, 2, tzinfo=UTC),
    )
    first = service.run()
    logs.pods, logs.containers, logs.images = _workload_rows()
    logs.pods[0].update({"PodUid": "pod-2", "ContainerID": "containerd://container-2"})
    logs.containers[0]["ContainerID"] = "containerd://container-2"
    logs.images.append({**logs.images[0], "_SubscriptionId": None, "Tag": "private-unbound"})
    second = service.run()
    third = service.run()

    deployments = service.store.read_dataset("exposure/workload_deployments")
    observations = service.store.read_dataset("exposure/workload_observations")
    checkpoints = service.store.read_dataset("exposure/workload_source_checkpoints")
    assert {row["pod_uid"] for row in deployments} == {"pod-1", "pod-2"}
    old = next(row for row in deployments if row["pod_uid"] == "pod-1")
    new = next(row for row in deployments if row["pod_uid"] == "pod-2")
    assert old["effective_generation"] == first["runId"]
    assert old["carried_forward"] is True
    assert new["effective_generation"] == third["runId"]
    assert second["runId"] != third["runId"]
    image_checkpoint = next(
        row for row in checkpoints if row["source_family"] == "container_image_inventory"
    )
    assert image_checkpoint["status"] == "partial"
    assert json.loads(image_checkpoint["unknown_reason_counts_json"])[
        "unverified_workload_scope"
    ] == 1
    assert "private-unbound" not in repr((observations, deployments, checkpoints))


def test_unverified_legacy_workload_cannot_be_carried_forward() -> None:
    from onboarding.ingestion_service import _validate_retained_workload_scope

    manifest = {
        "subscriptions": ["sub1"],
        "ontologyInventory": {
            "connection_id": "connection-1",
            "tenant_id": "tenant1",
            "subscriptions": ["sub1"],
        },
    }
    previous = {
        "exposure/workload_observations": [{
            "observation_id": "legacy-observation",
            "connection_id": "connection-1",
            "workspace_id": "workspace-1",
            "subscription_id": "sub1",
            "tenant_id": "system",
            "provenance_json": "{}",
        }],
    }

    with pytest.raises(ValueError, match="unverified scope"):
        _validate_retained_workload_scope(
            manifest, previous, connection_id="connection-1", tenant_id="tenant1",
            subscriptions=("sub1",),
            retained_workspaces={("connection-1", "workspace-1")},
        )


def test_container_insights_queries_are_fixed_minimal_and_bounded() -> None:
    from onboarding.monitor_logs import CONTAINER_INSIGHTS_QUERIES

    assert set(CONTAINER_INSIGHTS_QUERIES) == {
        "kube_pod_inventory",
        "container_inventory",
        "container_image_inventory",
    }
    expected_tables = {
        "kube_pod_inventory": "KubePodInventory",
        "container_inventory": "ContainerInventory",
        "container_image_inventory": "ContainerImageInventory",
    }
    for family, query in CONTAINER_INSIGHTS_QUERIES.items():
        assert query.splitlines()[0] == expected_tables[family]
        assert "| where TimeGenerated > ago(15m)" in query
        assert "| project " in query
        assert "| take 25000" in query
        assert "*" not in query

    image_query = CONTAINER_INSIGHTS_QUERIES["container_image_inventory"]
    assert "Tag=ImageTag" in image_query
    assert "Repository, Tag, _SubscriptionId" not in image_query


def test_exact_digest_and_observation_time_produce_one_deployment() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert len(result.deployments) == 1
    deployment = result.deployments[0]
    assert deployment["image_digest"] == DIGEST_A
    assert deployment["cluster_id"].endswith("/managedClusters/aks1")
    assert deployment["namespace"] == "payments"
    assert deployment["controller_kind"] == "Deployment"
    assert deployment["controller_name"] == "api"
    assert deployment["effective_generation"] == "generation-2"
    assert deployment["repository"] == "acr1.azurecr.io/api"
    assert deployment["tag"] == "v1"
    assert DIGEST_A in deployment["deployment_id"]
    moved_tag_images = [{**images[0], "Tag": "v2"}]
    moved_tag = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=moved_tag_images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )
    assert moved_tag.deployments[0]["deployment_id"] == deployment["deployment_id"]
    assert moved_tag.deployments[0]["tag"] == "v2"


@pytest.mark.parametrize(
    ("family", "field", "value", "reason"),
    [
        ("container", "ImageID", "", "no_exact_digest_observation"),
        ("container", "ImageID", "acr1.azurecr.io/api:v1", "no_exact_digest_observation"),
        ("container", "ImageID", DIGEST_B, "no_exact_digest_observation"),
        ("container", "ContainerID", "", "no_workload_observation"),
        ("pod", "ContainerID", "", "no_workload_observation"),
        ("both", "ContainerID", "", "no_workload_observation"),
        ("pod", "ContainerID", "other-container", "no_workload_observation"),
        ("container", "TimeGenerated", "", "missing_workload_provider_event_time"),
        ("pod", "TimeGenerated", "", "missing_workload_provider_event_time"),
        ("container", "TimeGenerated", "invalid", "malformed_workload_provider_event_time"),
        ("pod", "TimeGenerated", "invalid", "malformed_workload_provider_event_time"),
        ("container", "TimeGenerated", "2026-09-02T00:15:01Z", "stale_digest_observation"),
        ("pod", "TimeGenerated", "2026-09-02T00:15:01Z", "stale_digest_observation"),
    ],
)
def test_default_stream_proof_fails_closed_on_invalid_required_evidence(
    family: str, field: str, value: str, reason: str,
) -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    if family == "both":
        containers[0][field] = value
        pods[0][field] = value
    else:
        (containers if family == "container" else pods)[0][field] = value
    # Even an exact digest in Image or supplemental inventory cannot repair ImageID.
    containers[0]["Image"] = f"acr1.azurecr.io/api@{DIGEST_A}"
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_assessment_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert result.deployments == ()
    assert result.unknown_reasons == (reason,)


@pytest.mark.parametrize("empty_family", ["container", "pod"])
def test_healthy_empty_required_family_is_not_deployment_proof(empty_family: str) -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=[] if empty_family == "pod" else pods,
        container_rows=[] if empty_family == "container" else containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert result.deployments == ()
    assert result.unknown_reasons == (
        "no_exact_digest_observation" if empty_family == "container"
        else "no_workload_observation",
    )


@pytest.mark.parametrize("image_case", ["empty", "stale", "missing-time", "invalid-time", "mismatch", "fresh"])
def test_image_inventory_is_only_fresh_optional_corroboration(image_case: str) -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    if image_case == "empty":
        images = []
    elif image_case == "stale":
        images[0]["TimeGenerated"] = "2026-09-01T00:00:00Z"
    elif image_case == "missing-time":
        images[0].pop("TimeGenerated")
    elif image_case == "invalid-time":
        images[0]["TimeGenerated"] = "invalid"
    elif image_case == "mismatch":
        images[0]["ImageID"] = DIGEST_B

    common = {
        "connection_id": "connection-1",
        "workspace_id": "workspace-1",
        "defender_rows": [_defender_image_row()],
        "kube_pod_rows": pods,
        "container_rows": containers,
        "attempted_generation": "generation-2",
        "completed_at": OBSERVED,
    }
    baseline = normalize_workload_evidence(**common, image_rows=[])
    result = normalize_workload_evidence(**common, image_rows=images)
    assert len(result.deployments) == 1
    assert result.unknown_reasons == ()
    deployment = result.deployments[0]
    assert deployment["deployment_id"] == baseline.deployments[0]["deployment_id"]
    assert deployment["observed_at"] == OBSERVED
    provenance = json.loads(deployment["provenance_json"])
    assert bool(provenance["image_observation_id"]) is (image_case == "fresh")
    assert deployment["tag"] == ("v1" if image_case == "fresh" else "")


@pytest.mark.parametrize(
    ("offset_seconds", "expected_match", "expected_reason"),
    [
        (899, True, ""),
        (900, True, ""),
        (901, False, "stale_digest_observation"),
    ],
)
def test_exact_digest_join_fails_closed_at_fifteen_minute_boundary(
    offset_seconds: int,
    expected_match: bool,
    expected_reason: str,
) -> None:
    from intelligence.vulnerability.workload_inventory import (
        match_workload_digest,
    )

    defender_time = datetime.fromisoformat(OBSERVED)
    workload_time = defender_time + timedelta(seconds=offset_seconds)
    result = match_workload_digest(
        defender_digest=DIGEST_A,
        observed_digest=DIGEST_A,
        defender_observed_at=defender_time.isoformat(),
        workload_observed_at=workload_time.isoformat(),
    )

    assert result.matched is expected_match
    assert result.reason == expected_reason


def test_assessment_nested_digest_and_provider_event_time_produce_deployment() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_assessment_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert len(result.deployments) == 1
    assert result.deployments[0]["image_digest"] == DIGEST_A
    assert result.deployments[0]["defender_observed_at"] == OBSERVED
    assert result.unknown_reasons == ()


def test_missing_defender_provider_event_time_never_uses_completed_at() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[
            _defender_assessment_image_row(provider_event_time=None)
        ],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert result.deployments == ()
    assert result.unknown_reasons == (
        "missing_defender_provider_event_time",
    )


def test_malformed_defender_provider_event_time_remains_unknown() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[
            _defender_assessment_image_row(provider_event_time="not-a-time")
        ],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert result.deployments == ()
    assert result.unknown_reasons == (
        "malformed_defender_provider_event_time",
    )


def test_missing_workload_provider_event_time_never_uses_completed_at() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    for row in (*pods, *containers, *images):
        row.pop("TimeGenerated")
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_assessment_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert result.deployments == ()
    assert result.unknown_reasons == (
        "missing_workload_provider_event_time",
    )


def test_duplicate_defender_rows_produce_one_deployment_identity() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[
            _defender_assessment_image_row(),
            {**_defender_assessment_image_row(), "id": "defender-assessment-2"},
        ],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert len(result.deployments) == 1


def test_unproved_workload_links_remain_typed_unknown() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    cases = [
        (
            _defender_image_row(digest="sha256:not-a-digest"),
            _workload_rows(),
            "malformed_defender_digest",
        ),
        (
            _defender_image_row(),
            _workload_rows(digest=DIGEST_B),
            "no_exact_digest_observation",
        ),
        (
            _defender_image_row(),
            _workload_rows(observed_at="2026-09-02T01:00:00Z"),
            "stale_digest_observation",
        ),
    ]

    for defender, (pods, containers, images), reason in cases:
        result = normalize_workload_evidence(
            connection_id="connection-1",
            workspace_id="workspace-1",
            defender_rows=[defender],
            kube_pod_rows=pods,
            container_rows=containers,
            image_rows=images,
            attempted_generation="generation-2",
            completed_at=OBSERVED,
        )
        assert result.deployments == ()
        assert result.unknown_reasons == (reason,)


def test_fresh_exact_image_wins_over_stale_duplicate_observation() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    stale = {**images[0], "TimeGenerated": "2026-09-01T00:00:00Z"}
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=[stale, images[0]],
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert len(result.deployments) == 1
    assert result.unknown_reasons == ()


def test_conflicting_runtime_controller_evidence_remains_unknown() -> None:
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )

    pods, containers, images = _workload_rows()
    conflicting = {
        **pods[0],
        "ControllerName": "different-controller",
        "PodUid": "pod-conflict",
    }
    result = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=[pods[0], conflicting],
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )

    assert result.deployments == ()
    assert result.unknown_reasons == ("conflicting_runtime_evidence",)


def test_workload_schemas_are_additive_and_preserve_approval_role_ids() -> None:
    from fabric.schema_registry import schema_for
    from fabric.sync_service import FabricSyncService

    assert {
        "observation_id",
        "checkpoint_key",
        "checkpoint_key_version",
        "attempted_generation",
        "effective_generation",
    } <= set(schema_for("silver_workload_observations").names)
    assert {
        "deployment_id",
        "image_digest",
        "unknown_reason",
        "lkg_source_generation",
    } <= set(schema_for("silver_workload_deployments").names)
    assert {
        "checkpoint_key",
        "connection_id",
        "workspace_id",
        "source_family",
        "attempted_generation",
        "effective_generation",
        "unknown_reason_counts_json",
    } <= set(schema_for("metadata_workload_source_checkpoints").names)
    approval_field = schema_for("silver_remediation_approval_policies").field(
        "role_ids_json"
    )
    assert approval_field.nullable is True
    assert "silver_container_vulnerability_observations" in (
        FabricSyncService._WORKLOAD_APPEND_WRITE_TABLES
    )
    assert {
        "silver_container_registries",
        "silver_container_logical_images",
        "silver_container_image_digests",
    } <= FabricSyncService._WORKLOAD_MERGE_WRITE_TABLES


@pytest.mark.parametrize(
    ("defender_query_name", "defender_row"),
    [
        ("defender_assessments", _defender_assessment_image_row()),
        ("defender_subassessments", _defender_image_row()),
    ],
)
@pytest.mark.parametrize("optional_image_available", [False, True])
def test_ingestion_service_persists_the_exact_workload_slice(
    tmp_path: Path,
    defender_query_name: str,
    defender_row: dict[str, Any],
    optional_image_available: bool,
) -> None:
    from onboarding.config import ConnectorConfig
    from onboarding.ingestion_service import IngestionService

    pods, containers, images = _workload_rows()

    class Source:
        def fetch(self, specs, subscription_ids):
            assert subscription_ids == ["sub1"]
            return {
                spec.name: (
                    [
                        {
                            "id": "/subscriptions/sub1/resourceGroups/rg1/providers/Microsoft.OperationalInsights/workspaces/law1",
                            "name": "law1",
                            "subscriptionId": "sub1",
                            "resourceGroup": "rg1",
                            "workspaceId": "workspace-1",
                        }
                    ]
                    if spec.name == "inventory_log_analytics_workspaces"
                    else (
                        [defender_row]
                        if spec.name == defender_query_name
                        else []
                    )
                )
                for spec in specs
            }

    class Logs:
        def query_kube_pod_inventory(self, workspace_id):
            assert workspace_id == "workspace-1"
            return pods

        def query_container_inventory(self, workspace_id):
            assert workspace_id == "workspace-1"
            return containers

        def query_container_image_inventory(self, workspace_id):
            assert workspace_id == "workspace-1"
            if not optional_image_available:
                raise RuntimeError("Optional image inventory is unavailable")
            return images

    service = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=("sub1",),
            tenant_id="tenant1",
            connection_context={"connection_id": "connection-1"},
            cost_management_enabled=False,
        ),
        source=Source(),
        logs_client=Logs(),
        clock=lambda: datetime(2026, 9, 2, tzinfo=UTC),
    )

    manifest = service.run()

    assert manifest["datasets"]["exposure/workload_deployments"]["rowCount"] == 1
    deployments = service.store.read_dataset("exposure/workload_deployments")
    checkpoints = service.store.read_dataset("exposure/workload_source_checkpoints")
    assert deployments[0]["image_digest"] == DIGEST_A
    assert {row["source_family"] for row in checkpoints} == {
        "kube_pod_inventory",
        "container_inventory",
        "container_image_inventory",
    }
    observations = service.store.read_dataset("exposure/workload_observations")
    assert {row["tenant_id"] for row in checkpoints} == {"tenant1"}
    assert {row["tenant_id"] for row in observations} == {"tenant1"}
    assert {row["tenant_id"] for row in deployments} == {"tenant1"}


@pytest.mark.parametrize(
    ("mode", "invalid_id"),
    [
        ("invalid", None),
        ("invalid", ""),
        ("invalid", 42),
        ("invalid", "private/invalid"),
        ("missing", None),
        ("foreign", None),
        ("connection_case", None),
        ("connection_space", None),
        ("cross_subscription", None),
        ("subscription_conflict", None),
        ("new_workspace_failure", None),
        ("absent", None),
        ("empty", None),
    ],
)
def test_ingestion_retains_unresolved_workload_workspace_as_stale(
    tmp_path: Path, mode: str, invalid_id: object
) -> None:
    from onboarding.config import ConnectorConfig
    from onboarding.ingestion_service import IngestionService

    pods, containers, images = _workload_rows()

    class Source:
        def __init__(self) -> None:
            self.workspaces = [
                {"id": "/subscriptions/sub1/workspaces/a", "workspaceId": "workspace-a",
                 "subscriptionId": "sub1"},
                {"id": "/subscriptions/sub1/workspaces/b", "workspaceId": "workspace-b",
                 "subscriptionId": "sub1"},
            ]

        def fetch(self, specs, subscription_ids):
            return {
                spec.name: (
                    [dict(row) for row in self.workspaces]
                    if spec.name == "inventory_log_analytics_workspaces"
                    else [_defender_image_row()]
                    if spec.name == "defender_subassessments"
                    else []
                )
                for spec in specs
            }

    class Logs:
        def __init__(self) -> None:
            self.workspaces: list[str] = []
            self.fail_b = False
            self.fail_c = False

        def query_kube_pod_inventory(self, workspace_id):
            self.workspaces.append(workspace_id)
            return pods

        def query_container_inventory(self, workspace_id):
            if (
                self.fail_b and workspace_id.casefold() == "workspace-b"
            ) or (
                self.fail_c and workspace_id.casefold() == "workspace-c"
            ):
                raise TimeoutError("workspace query timed out")
            return containers

        def query_container_image_inventory(self, workspace_id):
            return images

    source = Source()
    if mode == "cross_subscription":
        source.workspaces[1]["subscriptionId"] = "sub2"
    logs = Logs()
    service = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=(
                ("sub1", "sub2")
                if mode in {"cross_subscription", "subscription_conflict"}
                else ("sub1",)
            ),
            tenant_id="tenant1",
            connection_context={"connection_id": "connection-1"},
            cost_management_enabled=False,
        ),
        source=source,
        logs_client=logs,
        clock=lambda: datetime(2026, 9, 2, tzinfo=UTC),
    )
    first = service.run()
    previous_observations = service.store.read_dataset("exposure/workload_observations")
    previous_deployments = service.store.read_dataset("exposure/workload_deployments")
    assert {row["workspace_id"] for row in previous_deployments} == {
        "workspace-a", "workspace-b"
    }

    logs.workspaces.clear()
    if mode == "invalid":
        source.workspaces[1]["workspaceId"] = invalid_id
    elif mode == "missing":
        source.workspaces[1].pop("workspaceId")
    elif mode == "foreign":
        source.workspaces[1]["subscriptionId"] = "other-subscription"
    elif mode in {"connection_case", "connection_space"}:
        from dataclasses import replace

        source.workspaces[1].pop("workspaceId")
        service.config = replace(
            service.config,
            connection_context={
                "connection_id": (
                    " CONNECTION-1 " if mode == "connection_space" else "CONNECTION-1"
                )
            },
        )
    elif mode == "cross_subscription":
        source.workspaces[1].pop("workspaceId")
    elif mode == "subscription_conflict":
        source.workspaces[1]["subscriptionId"] = "sub2"
        with pytest.raises(ValueError, match="conflicting identity or subscription"):
            service.run()
        assert service.store.read_dataset("exposure/workload_deployments") == previous_deployments
        return
    elif mode == "new_workspace_failure":
        read_verified_generation = service.store.read_verified_generation

        def reject_unneeded_workload_read(*args, **kwargs):
            if "exposure/workload_observations" in kwargs.get("required_datasets", set()):
                raise AssertionError("An unrelated failure must not reload prior workload data")
            return read_verified_generation(*args, **kwargs)

        service.store.read_verified_generation = reject_unneeded_workload_read
        source.workspaces.append({
            "id": "/subscriptions/sub1/workspaces/c",
            "workspaceId": "workspace-c",
            "subscriptionId": "sub1",
        })
        logs.fail_c = True
        second = service.run()
        deployments = service.store.read_dataset("exposure/workload_deployments")
        checkpoints = service.store.read_dataset("exposure/workload_source_checkpoints")
        assert {row["effective_generation"] for row in deployments} == {second["runId"]}
        assert {
            row["status"] for row in checkpoints
            if row["workspace_id"] == "workspace-c"
        } == {"complete", "unavailable"}
        return
    elif mode == "absent":
        source.workspaces.pop()
    else:
        source.workspaces.clear()
    second = service.run()
    observations = service.store.read_dataset("exposure/workload_observations")
    deployments = service.store.read_dataset("exposure/workload_deployments")
    checkpoints = service.store.read_dataset("exposure/workload_source_checkpoints")

    assert {
        row["observation_id"] for row in observations if row["workspace_id"] == "workspace-b"
    } == {
        row["observation_id"]
        for row in previous_observations
        if row["workspace_id"] == "workspace-b"
    }
    retained = next(row for row in deployments if row["workspace_id"] == "workspace-b")
    assert retained["carried_forward"] is True
    assert retained["effective_generation"] == first["runId"]
    advanced = next(row for row in deployments if row["workspace_id"] == "workspace-a")
    assert advanced["effective_generation"] == (
        first["runId"] if mode == "empty" else second["runId"]
    )
    assert logs.workspaces == ([] if mode == "empty" else ["workspace-a"])
    stale = [row for row in checkpoints if row["workspace_id"] == "workspace-b"]
    assert len(stale) == 3
    assert all(row["status"] == "stale" and row["effective_generation"] == first["runId"]
               for row in stale)
    assert all(row["attempted_generation"] == second["runId"] for row in stale)
    assert all("private/invalid" not in json.dumps(row) for row in checkpoints)
    assert all(
        json.loads(row["unknown_reason_counts_json"])["workspace_discovery_unavailable"] == 1
        for row in checkpoints
    )
    if mode == "missing":
        from dataclasses import replace

        service.config = replace(service.config, tenant_id="other-tenant")
        with pytest.raises(ValueError, match="different or unverified scope"):
            service.run()
        assert service.store.read_dataset("exposure/workload_deployments") == deployments
    elif mode in {"connection_case", "connection_space"}:
        source.workspaces[1]["workspaceId"] = "WORKSPACE-B"
        logs.fail_b = True
        third = service.run()
        carried = service.store.read_dataset("exposure/workload_deployments")
        retained = next(row for row in carried if row["workspace_id"] == "workspace-b")
        assert retained["carried_forward"] is True
        assert retained["effective_generation"] == first["runId"]
        assert retained["attempted_generation"] == third["runId"]
        service.config = replace(service.config, tenant_id="other-tenant")
        with pytest.raises(ValueError, match="different or unverified scope"):
            service.run()
        assert service.store.read_dataset("exposure/workload_deployments") == carried


@pytest.mark.parametrize("conflict", ["identity", "subscription"])
def test_unresolved_workspace_rejects_conflicting_prior_bindings(conflict: str) -> None:
    from intelligence.vulnerability.workload_inventory import (
        WorkloadDiscoveryFailure,
        WorkloadFailureCode,
        activate_workload_partitions,
    )

    previous = [
        {
            "connection_id": "connection-1",
            "workspace_id": "workspace-a",
            "subscription_id": "sub1",
            "source_family": "kube_pod_inventory",
            "effective_generation": "run-1",
        },
        {
            "connection_id": "connection-1",
            "workspace_id": "WORKSPACE-A" if conflict == "identity" else "workspace-a",
            "subscription_id": "sub2" if conflict == "subscription" else "sub1",
            "source_family": "container_inventory",
            "effective_generation": "run-1",
        },
    ]
    failure = WorkloadDiscoveryFailure(
        connection_id="connection-1",
        attempted_at=OBSERVED,
        completed_at=OBSERVED,
        error_code=WorkloadFailureCode.PROVIDER_UNAVAILABLE,
        error_summary="Workspace discovery is unavailable.",
    )
    with pytest.raises(ValueError, match="conflicting identity or subscription"):
        activate_workload_partitions(
            outcomes=[failure],
            defender_rows=[],
            attempted_generation="run-2",
            completed_at=OBSERVED,
            previous_checkpoints=previous,
        )


def test_retained_workload_scope_rejects_invalid_previous_workspace_id() -> None:
    from onboarding.ingestion_service import _validate_retained_workload_scope

    manifest = {
        "subscriptions": ["sub1"],
        "ontologyInventory": {
            "connection_id": "connection-1",
            "tenant_id": "tenant1",
            "subscriptions": ["sub1"],
        },
    }
    previous = {
        "exposure/workload_source_checkpoints": [{
            "connection_id": "connection-1",
            "workspace_id": "private/invalid",
            "subscription_id": "sub1",
            "tenant_id": "system",
        }],
    }
    with pytest.raises(ValueError, match="invalid workspace ID") as exc:
        _validate_retained_workload_scope(
            manifest, previous, connection_id="connection-1",
            tenant_id="tenant1", subscriptions=("sub1",),
        )
    assert "private/invalid" not in str(exc.value)


@pytest.mark.parametrize("valid_workspace", [True, False])
def test_first_incomplete_workload_discovery_never_invents_a_workspace(
    valid_workspace: bool,
) -> None:
    from intelligence.vulnerability.workload_inventory import (
        WorkloadDiscoveryFailure,
        acquire_workload_inventory,
        activate_workload_partitions,
    )

    pods, containers, images = _workload_rows()

    class Logs:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def query_kube_pod_inventory(self, workspace_id):
            self.calls.append(workspace_id)
            return pods

        def query_container_inventory(self, workspace_id):
            self.calls.append(workspace_id)
            return containers

        def query_container_image_inventory(self, workspace_id):
            self.calls.append(workspace_id)
            return images

    logs = Logs()
    discovered = [{"workspaceId": "invalid/private", "subscriptionId": "sub1"}]
    if valid_workspace:
        discovered.extend(
            [
                {"workspaceId": "workspace-a", "subscriptionId": "sub1"},
                {"workspaceId": "WORKSPACE-A", "subscriptionId": "SUB1"},
            ]
        )
    outcomes = acquire_workload_inventory(
        logs_client=logs,
        connection_id="connection-1",
        discovered_workspaces=discovered,
        subscriptions=["sub1"],
        clock=lambda: datetime(2026, 9, 2, tzinfo=UTC),
    )
    projection = activate_workload_partitions(
        outcomes=outcomes,
        defender_rows=[_defender_image_row()],
        attempted_generation="generation-1",
        completed_at=OBSERVED,
    )

    assert sum(isinstance(outcome, WorkloadDiscoveryFailure) for outcome in outcomes) == 1
    assert logs.calls == (["workspace-a"] * 3 if valid_workspace else [])
    assert {row["workspace_id"] for row in projection.checkpoints} == (
        {"workspace-a"} if valid_workspace else set()
    )
    assert projection.unknown_reasons == ("workspace_discovery_unavailable",)
    if valid_workspace:
        assert len(projection.deployments) == 1
        assert all(
            json.loads(row["unknown_reason_counts_json"])["workspace_discovery_unavailable"] == 1
            for row in projection.checkpoints
        )
    else:
        assert not projection.observations
        assert not projection.deployments


def test_failed_workspace_discovery_marks_requeried_workloads_as_uncertain(
    tmp_path: Path,
) -> None:
    from intelligence.vulnerability.acquisition import (
        AcquisitionFailure,
        AcquisitionFailureCode,
        AcquisitionSuccess,
        PagingProof,
        safe_error_summary,
    )
    from onboarding.config import ConnectorConfig
    from onboarding.ingestion_service import IngestionService

    pods, containers, images = _workload_rows()
    now = datetime(2026, 9, 2, tzinfo=UTC)

    class Source:
        fail_workspace_discovery = False

        def fetch(self, specs, subscription_ids):
            results = {}
            for spec in specs:
                common = {
                    "connection_id": "connection-1",
                    "query_name": spec.name,
                    "source_family": spec.source_family or spec.name,
                    "scope": tuple(subscription_ids),
                    "attempted_at": now,
                    "completed_at": now,
                }
                if spec.name == "inventory_log_analytics_workspaces" and self.fail_workspace_discovery:
                    code = AcquisitionFailureCode.PROVIDER_UNAVAILABLE
                    results[spec.name] = AcquisitionFailure(
                        **common,
                        error_code=code,
                        error_summary=safe_error_summary(code),
                    )
                    continue
                rows = (
                    [
                        {
                            "id": "/subscriptions/sub1/workspaces/a",
                            "workspaceId": "workspace-a",
                            "subscriptionId": "sub1",
                        }
                    ]
                    if spec.name == "inventory_log_analytics_workspaces"
                    else [_defender_image_row()]
                    if spec.name == "defender_subassessments"
                    else []
                )
                results[spec.name] = AcquisitionSuccess(
                    **common,
                    paging=PagingProof(1, max(len(rows), 1), 1, len(rows), True),
                    watermark=None,
                    sequence=spec.name,
                    rows=tuple(rows),
                )
            return results

    class Logs:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def query_kube_pod_inventory(self, workspace_id):
            self.calls.append(workspace_id)
            return pods

        def query_container_inventory(self, workspace_id):
            self.calls.append(workspace_id)
            return containers

        def query_container_image_inventory(self, workspace_id):
            self.calls.append(workspace_id)
            return images

    source = Source()
    logs = Logs()
    service = IngestionService(
        ConnectorConfig(
            output_dir=tmp_path,
            subscriptions=("sub1",),
            tenant_id="tenant1",
            connection_context={"connection_id": "connection-1"},
            cost_management_enabled=False,
        ),
        source=source,
        logs_client=logs,
        clock=lambda: now,
    )
    service.run()
    source.fail_workspace_discovery = True
    second = service.run()
    checkpoints = service.store.read_dataset("exposure/workload_source_checkpoints")

    assert len(checkpoints) == 3
    assert all(row["status"] == "complete" for row in checkpoints)
    assert all(row["effective_generation"] == second["runId"] for row in checkpoints)
    assert all(
        json.loads(row["unknown_reason_counts_json"])["workspace_discovery_unavailable"] == 1
        for row in checkpoints
    )
    discovery_status = next(
        row
        for row in service.store.read_dataset("situations/source_status")
        if row["source_family"] == "log_analytics_workspace_discovery"
    )
    assert discovery_status["completeness"] == "stale"
    from dataclasses import replace

    logs.calls.clear()
    service.config = replace(service.config, tenant_id="other-tenant")
    with pytest.raises(ValueError, match="different or unverified scope"):
        service.run()
    assert logs.calls == []


@pytest.mark.parametrize("failure", ["partial", "missing_column"])
def test_incomplete_logs_response_preserves_the_prior_workload_partition(failure: str) -> None:
    import httpx

    from intelligence.vulnerability.workload_inventory import (
        acquire_workload_inventory,
        activate_workload_partitions,
        normalize_workload_evidence,
    )
    from onboarding.monitor_logs import AzureMonitorLogsClient

    pods, containers, images = _workload_rows()
    first = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-a",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-1",
        completed_at=OBSERVED,
    )
    rows_by_table = {
        "KubePodInventory": pods,
        "ContainerInventory": containers,
        "ContainerImageInventory": images,
    }

    class Credential:
        def get_token(self, scope):
            return type("Token", (), {"token": "test-token"})()

    def requester(method, url, **kwargs):
        table = kwargs["json"]["query"].splitlines()[0]
        rows = rows_by_table[table]
        columns = list(rows[0])
        if table == "ContainerInventory" and failure == "missing_column":
            columns.remove("ContainerID")
        payload = {
            "tables": [
                {
                    "columns": [{"name": column} for column in columns],
                    "rows": [[row.get(column, "sub1") for column in columns] for row in rows],
                }
            ]
        }
        if table == "ContainerInventory" and failure == "partial":
            payload["error"] = {"code": "PartialError", "message": "private provider detail"}
        return httpx.Response(200, json=payload)

    outcomes = acquire_workload_inventory(
        logs_client=AzureMonitorLogsClient(Credential(), requester=requester),
        connection_id="connection-1",
        discovered_workspaces=[{"workspaceId": "workspace-a", "subscriptionId": "sub1"}],
        subscriptions=["sub1"],
        clock=lambda: datetime(2026, 9, 2, tzinfo=UTC),
    )
    second = activate_workload_partitions(
        outcomes=outcomes,
        defender_rows=[_defender_image_row()],
        attempted_generation="generation-2",
        completed_at=OBSERVED,
        previous_observations=first.observations,
        previous_deployments=first.deployments,
        previous_checkpoints=first.checkpoints,
    )

    failed = next(
        row for row in second.checkpoints if row["source_family"] == "container_inventory"
    )
    assert failed["status"] == "stale"
    assert failed["effective_generation"] == "generation-1"
    assert second.deployments[0]["carried_forward"] is True
    assert second.deployments[0]["effective_generation"] == "generation-1"
    assert "private provider detail" not in repr(second.checkpoints)


def test_granular_container_pipeline_round_trips_and_projects_exact_impact(
    tmp_path: Path,
) -> None:
    from fabric.dataset_mapper import InventoryDatasetMapper
    from fabric_pipelines.vulnerability_pipeline import (
        ContainerExposureFabricWriter,
        project_container_exposure,
    )
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )
    from onboarding.ingestion_storage import DatasetStore
    from storage.delta_writer import DeltaWriter

    payload = {
        "resources": [
            {
                "id": REGISTRY,
                "name": "acr1",
                "type": "Microsoft.ContainerRegistry/registries",
                "location": "australiaeast",
                "subscriptionId": "sub1",
                "resourceGroup": "rg1",
                "tenantId": "tenant1",
            }
        ],
        "defender_assessments": [
            _granular_image_row(
                "openssl",
                ["Critical"],
                ["CVE-2026-1001"],
            )
        ],
    }
    graph = Normalizer(
        {"connection_id": "connection-1"}
    ).normalize(
        payload,
        datetime(2026, 9, 2, tzinfo=UTC),
        run_id="generation-2",
    )
    source = tmp_path / "source"
    store = DatasetStore(source)
    store.publish(
        graph,
        payload,
        {
            "runId": "generation-2",
            "startedAt": OBSERVED,
            "status": "completed",
        },
    )
    snapshot = store.current_generation()
    assert snapshot is not None
    datasets = InventoryDatasetMapper().load(snapshot, "fabric-run-2")

    pods, containers, images = _workload_rows()
    workload = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-2",
        completed_at=OBSERVED,
    )
    datasets.update(
        {
            "silver_workload_deployments": list(workload.deployments),
            "metadata_workload_source_checkpoints": list(
                workload.checkpoints
            ),
        }
    )
    projection = project_container_exposure(datasets)
    assert len(projection.findings) == 1
    finding = projection.findings[0]
    assert finding["target_kind"] == "container_image"
    assert finding["image_digest"] == DIGEST_A
    assert finding["cve_id"] == "CVE-2026-1001"
    assert finding["deployment_state"] == "observed_exact_digest"
    assert finding["represented_workload_count"] == 1
    assert finding["total_workload_count"] == 1
    assert finding["unknown_workload_count"] == 0
    assert finding["workload_checkpoint_generations"] == ["generation-2"]
    assert finding["server_patch_eligible"] is False
    assert finding["impact_score"] > 0
    assert projection.coverage["represented_workload_count"] == 1
    assert projection.coverage["total_workload_count"] == 1

    writer = ContainerExposureFabricWriter(
        table_root=tmp_path / "Tables",
        delta_writer=DeltaWriter(),
    )
    writer.publish(datasets)
    reread = writer.read_products()
    repeated = writer.publish(reread)
    projected_again = project_container_exposure(reread)
    assert projected_again == projection
    assert all(
        result.rows_added == 0
        and result.rows_changed == 0
        and result.rows_removed == 0
        for result in repeated.values()
    ), {table: result for table, result in repeated.items()}


def test_partial_scope_round_trips_carried_and_fresh_workloads_to_ontology(
    tmp_path: Path,
) -> None:
    from fabric.dataset_mapper import (
        GranularExposureOntologyMapper,
        InventoryDatasetMapper,
    )
    from fabric_pipelines.vulnerability_pipeline import (
        CONTAINER_EXPOSURE_CURRENT_TABLE,
        materialize_container_exposure_tables,
    )
    from intelligence.vulnerability.workload_inventory import (
        normalize_workload_evidence,
    )
    from onboarding.ingestion_storage import DatasetStore
    from ontology.graph_queries import OntologyQueryService

    payload = {
        "resources": [{
            "id": REGISTRY,
            "name": "acr1",
            "type": "Microsoft.ContainerRegistry/registries",
            "subscriptionId": "sub1",
            "resourceGroup": "rg1",
            "tenantId": "tenant1",
        }],
        "defender_assessments": [
            _granular_image_row("openssl", ["Critical"], ["CVE-2026-1001"])
        ],
    }
    source_graph = Normalizer({"connection_id": "connection-1"}).normalize(
        payload, datetime(2026, 9, 2, tzinfo=UTC), run_id="generation-2"
    )
    store = DatasetStore(tmp_path / "source")
    store.publish(source_graph, payload, {
        "runId": "generation-2", "startedAt": OBSERVED, "status": "completed",
    })
    snapshot = store.current_generation()
    assert snapshot is not None
    datasets = InventoryDatasetMapper().load(snapshot, "fabric-run-2")

    pods, containers, images = _workload_rows()
    previous = normalize_workload_evidence(
        connection_id="connection-1",
        workspace_id="workspace-1",
        defender_rows=[_defender_image_row()],
        kube_pod_rows=pods,
        container_rows=containers,
        image_rows=images,
        attempted_generation="generation-1",
        completed_at=OBSERVED,
    )
    pods, containers, images = _workload_rows()
    pods[0].update({"PodUid": "pod-2", "ContainerID": "containerd://container-2"})
    containers[0]["ContainerID"] = "containerd://container-2"
    images.append({**images[0], "_SubscriptionId": None})
    workload = _scope_projection(pods, containers, images, previous=previous)
    datasets.update({
        "silver_workload_deployments": list(workload.deployments),
        "metadata_workload_source_checkpoints": list(workload.checkpoints),
    })
    datasets[CONTAINER_EXPOSURE_CURRENT_TABLE] = materialize_container_exposure_tables(
        datasets, projected_at=OBSERVED, source_generation="generation-2"
    )[CONTAINER_EXPOSURE_CURRENT_TABLE]

    mapper = GranularExposureOntologyMapper()
    graph = mapper.project(datasets, ontology_generation_id="ontology-partial")
    restored = mapper.to_fabric(graph)
    impact = OntologyQueryService(graph.entities, graph.relationships).image_vulnerability_impact(
        "CVE-2026-1001"
    )
    fresh_id = next(
        row["deployment_id"] for row in workload.deployments if row["pod_uid"] == "pod-2"
    )
    finding = datasets[CONTAINER_EXPOSURE_CURRENT_TABLE][0]

    assert {row["pod_uid"] for row in restored["silver_workload_deployments"]} == {
        "pod-1", "pod-2"
    }
    assert impact["represented_count"] == 1
    assert impact["items"][0]["deployment_id"] == fresh_id
    assert impact["excluded_reasons"] == {"unverified_workload_scope": 1}
    assert impact["completeness"] == "unknown"
    assert finding["workload_ids"] == [fresh_id]
    assert finding["represented_workload_count"] == 1
    assert finding["unknown_workload_count"] == 1
    assert json.loads(finding["unknown_reason_counts_json"])[
        "stale_workload_evidence"
    ] == 1


def test_container_projection_preserves_unknown_coverage_without_inference(
    tmp_path: Path,
) -> None:
    from fabric.dataset_mapper import InventoryDatasetMapper
    from fabric_pipelines.vulnerability_pipeline import (
        project_container_exposure,
    )
    from intelligence.vulnerability.workload_inventory import (
        WorkloadFailureCode,
        WorkloadQueryFailure,
        activate_workload_partitions,
    )
    from onboarding.ingestion_storage import DatasetStore

    payload = {
        "resources": [
            {
                "id": REGISTRY,
                "name": "acr1",
                "type": "Microsoft.ContainerRegistry/registries",
                "subscriptionId": "sub1",
                "resourceGroup": "rg1",
                "tenantId": "tenant1",
            }
        ],
        "defender_assessments": [
            _granular_image_row(
                "openssl",
                ["Critical"],
                ["CVE-2026-1001"],
            )
        ],
    }
    graph = Normalizer(
        {"connection_id": "connection-1"}
    ).normalize(
        payload,
        datetime(2026, 9, 2, tzinfo=UTC),
        run_id="generation-unknown",
    )
    store = DatasetStore(tmp_path / "source")
    store.publish(
        graph,
        payload,
        {
            "runId": "generation-unknown",
            "startedAt": OBSERVED,
            "status": "completed",
        },
    )
    snapshot = store.current_generation()
    assert snapshot is not None
    datasets = InventoryDatasetMapper().load(snapshot, "fabric-unknown")
    outcomes = [
        WorkloadQueryFailure(
            connection_id="connection-1",
            workspace_id="workspace-1",
            subscription_id="sub1",
            source_family=family,
            source_table={
                "kube_pod_inventory": "KubePodInventory",
                "container_inventory": "ContainerInventory",
                "container_image_inventory": "ContainerImageInventory",
            }[family],
            query_version=f"container-insights-{family}-v1",
            attempted_at=OBSERVED,
            completed_at=OBSERVED,
            error_code=WorkloadFailureCode.PROVIDER_TIMEOUT,
            error_summary="Container Insights query timed out.",
        )
        for family in (
            "kube_pod_inventory",
            "container_inventory",
            "container_image_inventory",
        )
    ]
    unknown = activate_workload_partitions(
        outcomes=outcomes,
        defender_rows=[_defender_image_row()],
        attempted_generation="generation-unknown",
        completed_at=OBSERVED,
    )
    datasets.update(
        {
            "silver_workload_deployments": list(unknown.deployments),
            "metadata_workload_source_checkpoints": list(
                unknown.checkpoints
            ),
        }
    )

    projection = project_container_exposure(datasets)

    assert projection.findings[0]["deployment_state"] == "unknown"
    assert projection.findings[0]["represented_workload_count"] == 0
    assert projection.findings[0]["total_workload_count"] == 1
    assert projection.findings[0]["unknown_workload_count"] == 1
    assert projection.findings[0]["unknown_reason_counts"] == {
        "source_unavailable": 1
    }
    assert projection.findings[0]["workload_ids"] == []
    assert projection.findings[0]["business_service_ids"] == []
    assert projection.findings[0]["server_patch_eligible"] is False
    assert projection.coverage == {
        "represented_workload_count": 0,
        "total_workload_count": 1,
        "unknown_workload_count": 1,
        "unknown_reason_counts": {"source_unavailable": 1},
    }

    datasets["metadata_workload_source_checkpoints"] = []
    unobserved = project_container_exposure(datasets)
    assert unobserved.findings[0]["deployment_state"] == "unknown"
    assert unobserved.findings[0]["unknown_reason_counts"] == {"source_unavailable": 1}
    assert unobserved.coverage["unknown_workload_count"] == 1


def _resolution_row(
    package: str,
    status: str,
    cves: list[str],
    *,
    digest: str = DIGEST_A,
    target: str = IMAGE,
) -> dict:
    row = _granular_image_row(package, ["High"] * len(cves), cves, digest=digest)
    row["id"] = f"{target}/providers/Microsoft.Security/assessments/{package}"
    row["properties"]["resourceDetails"]["Id"] = target
    row["properties"]["status"] = {"code": status}
    return row


def test_resolution_all_inactive_digest_yields_one_image_level_record() -> None:
    rows = [
        _resolution_row("openssl", "Healthy", ["CVE-2026-1001"]),
        _resolution_row("pip", "NotApplicable", []),
        _resolution_row("tar", "Resolved", ["CVE-2026-1002"]),
    ]

    records = normalize_container_image_resolutions(rows, OBSERVED)

    assert len(records) == 1
    record = records[0]
    assert record["entityType"] == "ContainerImageResolution"
    assert record["resolutionLevel"] == "image"
    assert record["imageDigest"] == DIGEST_A
    assert record["cveId"] == ""
    assert record["tenantId"] == "tenant1"
    assert record["subscriptionId"] == "sub1"
    assert record["status"] in {"Healthy", "NotApplicable", "Resolved"}
    assert record["lastAssessedAt"] == OBSERVED


def test_resolution_names_only_cves_no_unhealthy_row_still_names() -> None:
    rows = [
        _resolution_row("openssl", "Unhealthy", ["CVE-2026-1001", "CVE-2026-1002"]),
        _resolution_row("pip", "Healthy", ["CVE-2026-1002", "CVE-2026-1003"]),
        _resolution_row("tar", "Resolved", ["CVE-2026-1004"]),
    ]

    records = normalize_container_image_resolutions(rows, OBSERVED)

    assert {(r["resolutionLevel"], r["cveId"]) for r in records} == {
        ("cve", "CVE-2026-1003"),
        ("cve", "CVE-2026-1004"),
    }
    assert {r["imageDigest"] for r in records} == {DIGEST_A}


def test_resolution_unhealthy_digest_without_inactive_cves_yields_nothing() -> None:
    rows = [
        _resolution_row("openssl", "Unhealthy", ["CVE-2026-1001"]),
        _resolution_row("pip", "Healthy", []),
    ]

    assert normalize_container_image_resolutions(rows, OBSERVED) == []


@pytest.mark.parametrize("same_target", [True, False])
def test_resolution_holds_digest_with_unhealthy_row_that_parses_no_cve(
    same_target: bool,
) -> None:
    other_target = IMAGE if same_target else f"{REGISTRY}/securityentitydata/other"
    rows = [
        _resolution_row("openssl", "Healthy", ["CVE-2026-1001"]),
        _resolution_row("pip", "Healthy", []),
        _resolution_row("tar", "Unhealthy", [], target=other_target),
    ]

    assert normalize_container_image_resolutions(rows, OBSERVED) == []


def test_resolution_holds_digest_with_unhealthy_row_in_another_target_group() -> None:
    other = f"{REGISTRY}/securityentitydata/other"
    rows = [
        _resolution_row("openssl", "Healthy", ["CVE-2026-1001"]),
        _resolution_row("tar", "Unhealthy", ["CVE-2026-1009"], target=other),
    ]

    records = normalize_container_image_resolutions(rows, OBSERVED)

    assert [(r["resolutionLevel"], r["cveId"]) for r in records] == [
        ("cve", "CVE-2026-1001")
    ]


def test_resolution_holds_target_whose_active_row_has_no_parseable_digest() -> None:
    broken = _resolution_row("tar", "Unhealthy", ["CVE-2026-1001"])
    broken["properties"]["resourceAdditionalData"] = "not-json"
    rows = [_resolution_row("openssl", "Healthy", ["CVE-2026-1001"]), broken]

    assert normalize_container_image_resolutions(rows, OBSERVED) == []


def test_resolution_ignores_rows_with_unknown_status_and_missing_digest() -> None:
    unknown = _resolution_row("tar", "Unknown", [])
    no_digest = _resolution_row("pip", "Healthy", [], digest="", target=f"{REGISTRY}/securityentitydata/x")

    assert normalize_container_image_resolutions([unknown], OBSERVED) == []
    assert normalize_container_image_resolutions([no_digest], OBSERVED) == []


def test_resolution_leaves_exposure_and_products_unchanged() -> None:
    held = [
        _resolution_row("openssl", "Healthy", ["CVE-2026-1001"]),
        _resolution_row("tar", "Unhealthy", [], digest=DIGEST_A),
        _resolution_row("pip", "Unhealthy", ["CVE-2026-2001"], digest=DIGEST_B, target=f"{REGISTRY}/securityentitydata/b"),
        _resolution_row("zlib", "Healthy", ["CVE-2026-2002"], digest=DIGEST_B, target=f"{REGISTRY}/securityentitydata/b"),
    ]
    before_rows = json.dumps(held, sort_keys=True)

    exposure = normalize_container_image_exposure(held, OBSERVED)
    products = normalize_container_image_products(held, OBSERVED, source_generation="g1")
    normalize_container_image_resolutions(held, OBSERVED)

    assert json.dumps(held, sort_keys=True) == before_rows
    assert normalize_container_image_exposure(held, OBSERVED) == exposure
    assert normalize_container_image_products(held, OBSERVED, source_generation="g1") == products
    assert {e["imageDigest"] for e in exposure} == {DIGEST_A, DIGEST_B}


def test_normalizer_persists_resolution_outside_graph_relationships() -> None:
    payload = {
        "resources": [
            {
                "id": REGISTRY,
                "name": "acr1",
                "type": "Microsoft.ContainerRegistry/registries",
                "location": "australiaeast",
                "subscriptionId": "sub1",
                "resourceGroup": "rg1",
                "tenantId": "tenant1",
            }
        ],
        "defender_assessments": [_resolution_row("openssl", "Healthy", ["CVE-2026-1001"])],
    }

    graph = Normalizer().normalize(payload, datetime(2026, 9, 2, tzinfo=UTC))

    resolutions = graph.entities["ContainerImageResolution"]
    assert len(resolutions) == 1
    assert graph.entities["ContainerImageExposure"] == []
    resolution_id = resolutions[0]["id"]
    assert not [
        edge
        for edge in graph.relationships
        if resolution_id in (edge["subjectId"], edge["objectId"])
    ]
