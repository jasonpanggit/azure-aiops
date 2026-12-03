FROM aiopsdevacr7h0ih3.azurecr.io/aiops-api@sha256:c4b99cd08f68fffd3e543f5577660515de63213c93345aaf1ef8d5ad41fccd12

USER root
COPY patch_publication_cli.py /tmp/patch_publication_cli.py
RUN python /tmp/patch_publication_cli.py \
    && python -c "from pathlib import Path; compile(Path('/app/src/intelligence/inventory/publication_cli.py').read_text(), 'publication_cli.py', 'exec')" \
    && PYTHONDONTWRITEBYTECODE=1 python -c "from intelligence.inventory.publication_cli import main" \
    && rm /tmp/patch_publication_cli.py
USER aiops
