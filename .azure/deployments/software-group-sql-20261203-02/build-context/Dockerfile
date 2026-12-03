FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:4545123082c1ec22097d5fadd0107016eaab1d6af5ad8a1304999c636d9ddcbd

COPY src/api/routers/inventory.py /app/src/api/routers/inventory.py
COPY src/api/runtime.py /app/src/api/runtime.py
COPY src/api/dependencies.py /app/src/api/dependencies.py
COPY src/api/grants.py /app/src/api/grants.py
COPY src/operations/azure_mcp.py /app/src/operations/azure_mcp.py
COPY src/intelligence/inventory/product_reader.py /app/src/intelligence/inventory/product_reader.py
COPY src/intelligence/inventory/query_adapter.py /app/src/intelligence/inventory/query_adapter.py
COPY src/intelligence/inventory/rollout.py /app/src/intelligence/inventory/rollout.py
COPY src/intelligence/inventory/sql_availability.py /app/src/intelligence/inventory/sql_availability.py

RUN python -c "import hashlib,pathlib; expected={'src/api/routers/inventory.py':'bfc9e87d1a0b93c1fcb026d553a3f283abdeff3f7009951cc5b0c20b951b04e0','src/api/runtime.py':'65970d966d5862886876ee964603aa8b67ea1e11fee134196d46a8b1583c7097','src/api/dependencies.py':'23ae1898a3ccf5fc105524ecfaca5ffd4fe7a5f40f42b0e2ba4717fee25ef857','src/api/grants.py':'200c1d5d2202119c539254d51c20186540740fbb8129e02e161a6b56902b13aa','src/operations/azure_mcp.py':'c36b83c7bfd24c4eeca7a636878a027da6c0bb78b5f4c852de8356dd996a27ff','src/intelligence/inventory/product_reader.py':'e684467b09e76952f054f136fc93420e67e6c31698c87a4ca68c2b3e5d546d83','src/intelligence/inventory/query_adapter.py':'5314860449a25146c323859e12d7e0e823f7027dc8cc4e8c772db235a2f4574a','src/intelligence/inventory/rollout.py':'ff6b4758689f369f0400d2731439f2f2a7b471b3b3d124e375b69d8bf9c73ce9','src/intelligence/inventory/sql_availability.py':'01508c2d97edc2852a085620740152bc3153012b3de2ae501dcfd8b5d8156fed'}; root=pathlib.Path('/app'); assert all(hashlib.sha256((root/name).read_bytes()).hexdigest()==digest for name,digest in expected.items())" \
    && python -m compileall -q /app/src/api/routers/inventory.py /app/src/api/runtime.py /app/src/api/dependencies.py /app/src/api/grants.py /app/src/operations/azure_mcp.py /app/src/intelligence/inventory/product_reader.py /app/src/intelligence/inventory/query_adapter.py /app/src/intelligence/inventory/rollout.py /app/src/intelligence/inventory/sql_availability.py \
    && python -c "import api.runtime, api.grants, operations.azure_mcp; from intelligence.inventory.sql_availability import FabricSqlInventoryAvailability; assert callable(getattr(FabricSqlInventoryAvailability, 'software_source_status', None))"
