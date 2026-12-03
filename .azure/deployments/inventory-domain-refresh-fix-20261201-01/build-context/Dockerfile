FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:1ba5c13e9a63bfb2b86735d18fb0d760c0e6916a7651f72f386b780553f80ec7

COPY src/fabric/domain_refresh.py /app/src/fabric/domain_refresh.py

RUN PYTHONDONTWRITEBYTECODE=1 python -c "import hashlib, pathlib; p=pathlib.Path('/app/src/fabric/domain_refresh.py'); source=p.read_bytes(); assert hashlib.sha256(source).hexdigest() == '443457c7947557b56603f319c209f8e2e05964f42e3fae5daab1b9978fee6f87'; compile(source, str(p), 'exec')" \
    && PYTHONDONTWRITEBYTECODE=1 python -c "import fabric.domain_refresh"
