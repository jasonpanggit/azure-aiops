FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:05d90119a40ec012784b7c302983f00bdd8a199561534d9af7ab1dde4bf1a2eb

RUN PYTHONDONTWRITEBYTECODE=1 python -c "import hashlib, pathlib; root=pathlib.Path('/app/src/fabric'); assert hashlib.sha256((root/'sync_service.py').read_bytes()).hexdigest() == '760fe52748e3914720e71a44fad28b86526638fe45e4d1ceaf2fbb02f3afe113'; assert hashlib.sha256((root/'domain_refresh.py').read_bytes()).hexdigest() == '443457c7947557b56603f319c209f8e2e05964f42e3fae5daab1b9978fee6f87'"

COPY src/fabric/sync_service.py /app/src/fabric/sync_service.py
COPY src/fabric/domain_refresh.py /app/src/fabric/domain_refresh.py
COPY --chown=aiops verify_publisher.py /tmp/verify_publisher.py

RUN PYTHONDONTWRITEBYTECODE=1 python -c "import hashlib, pathlib; root=pathlib.Path('/app/src/fabric'); files={'sync_service.py':'5d798fc6c70a071555e6bc73603c2b5a14f663fabc83f78db8238c7293866e38','domain_refresh.py':'d4ae59b7c6425c7027a6d5d507af6cc3d15fb88466b73e58ebdacaa787ffb91a'}; assert all(hashlib.sha256((root/name).read_bytes()).hexdigest() == digest for name,digest in files.items()); [compile((root/name).read_bytes(),str(root/name),'exec') for name in files]" \
    && PYTHONDONTWRITEBYTECODE=1 python /tmp/verify_publisher.py \
    && rm /tmp/verify_publisher.py
