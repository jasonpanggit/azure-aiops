from pathlib import Path

path = Path("/app/src/intelligence/inventory/publication_cli.py")
source = path.read_text(encoding="utf-8")
before = """                assert_lock_held=lock.assert_held,
                graph_refresher=refresher,
            )"""
after = """                assert_lock_held=lock.assert_held,
                graph_refresher=refresher,
                combined_bootstrap_generation=os.environ.get(
                    "AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", ""
                ).strip(),
            )"""
if source.count(before) != 1:
    raise SystemExit("publisher domain-refresh callsite was not unique")
path.write_text(source.replace(before, after, 1), encoding="utf-8")
