FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:e8e179188693d65059ea99b3a9c00d0c0992be73069d0a8a204c937d5e95b107

COPY src/intelligence/inventory/rollout.py /app/src/intelligence/inventory/rollout.py

RUN python -c "import hashlib,pathlib; p=pathlib.Path('/app/src/intelligence/inventory/rollout.py'); assert hashlib.sha256(p.read_bytes()).hexdigest()=='90433b632f5718fbd90cc691ff1815858ad7c832f7eb5eb75db0dbdc624aae18'" \
    && python -m compileall -q /app/src/intelligence/inventory/rollout.py \
    && python -c "from intelligence.inventory.rollout import StagedInventoryReadPort; from intelligence.inventory.service import InventoryService; assert callable(getattr(InventoryService, 'mapping_collection', None)); assert callable(getattr(InventoryService, 'software_collection', None))"
