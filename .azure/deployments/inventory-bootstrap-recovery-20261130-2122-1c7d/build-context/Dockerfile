FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:693dff7ac2a04d2acd274685edb0dcd2a2f644e2191533132adac43f524f50e5

COPY src/fabric/domain_bootstrap.py /app/src/fabric/domain_bootstrap.py

RUN python -c "from pathlib import Path; compile(Path('/app/src/fabric/domain_bootstrap.py').read_text(), 'domain_bootstrap.py', 'exec')" \
    && PYTHONDONTWRITEBYTECODE=1 python -c "from fabric.domain_bootstrap import _bootstrap_combined"
