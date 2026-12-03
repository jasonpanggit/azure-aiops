FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:dbc0a083cb5970f376ccd2b7b303749a2a19cf61a6b02d03feac9e5fad721480

USER root
COPY --chown=10001:10001 src/intelligence/inventory/sources/arg.py /app/src/intelligence/inventory/sources/arg.py
RUN python -c "from intelligence.inventory.sources.arg import inventory_log_analytics_workspace_specs; spec = inventory_log_analytics_workspace_specs()[0]; assert spec.version == 'inventory-cti-dcr-workspaces-v1'; assert 'ChangeTracking-' in spec.query and 'destination.workspaceId' in spec.query; assert 'microsoft.operationalinsights/workspaces' not in spec.query"

USER aiops
