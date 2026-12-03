FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107

COPY src/intelligence/inventory/rollout.py /app/src/intelligence/inventory/rollout.py

RUN python -c "import hashlib,pathlib; p=pathlib.Path('/app/src/intelligence/inventory/rollout.py'); assert hashlib.sha256(p.read_bytes()).hexdigest()=='498427e728729e4eeec84d8bad867b91fa09857a20edcb4a1f3b72273ea31e6e'" \
    && python -m compileall -q /app/src/intelligence/inventory/rollout.py \
    && python -c "from intelligence.inventory.rollout import StagedInventoryReadPort, _software_collection; from intelligence.inventory.service import InventoryService; from intelligence.inventory.read_port import InventoryReadPort; from intelligence.inventory.query_adapter import FabricSqlInventoryQueryAdapter; assert callable(getattr(InventoryService, 'mapping_collection', None)); assert callable(getattr(InventoryService, 'software_collection', None)); assert not callable(getattr(InventoryReadPort, 'software_collection', None)); assert callable(getattr(FabricSqlInventoryQueryAdapter, 'list_software_groups', None)); assert callable(getattr(FabricSqlInventoryQueryAdapter, 'software_source_status', None)); assert callable(_software_collection)"
