"""Offline compatibility checks for explicitly supplied Fabric clients."""

from __future__ import annotations

from fabric import data_access_roles, table_maintenance


def test_explicit_clients_do_not_construct_default_clients(monkeypatch):
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", "different-tenant")

    def forbidden():
        raise AssertionError("default client must not be constructed")

    monkeypatch.setattr(data_access_roles, "_default_fabric_client", forbidden)
    monkeypatch.setattr(table_maintenance, "_default_fabric_client", forbidden)

    class Client:
        def request(self, method, path):
            assert (method, path) == ("GET", "/workspaces/other/items/item")
            return {"type": "MirroredWarehouse"}

        def iter_items(self, path):
            if path.endswith("/dataAccessRoles"):
                return iter([{"name": "reader"}])
            assert path == "/workspaces/other/items/item/jobs/instances"
            return iter([])

    client = Client()
    assert data_access_roles.list_roles("other", "item", client=client) == [{"name": "reader"}]
    assert table_maintenance.last_maintenance_status("other", "item", client=client)["status"] == (
        "no_runs_recorded"
    )
