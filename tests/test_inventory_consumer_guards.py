"""Regression guards for the inventory identity ownership boundary."""

import ast
import operator
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
IDENTITY_CONSUMERS = (
    ROOT / "src/api",
    ROOT / "src/onboarding/agent_queries.py",
    ROOT / "src/operations",
    ROOT / "src/semantic",
)
EXCLUDED = {
    ROOT / "src/onboarding/inventory_read_adapter.py",
    ROOT / "src/onboarding/ingestion_storage.py",
    ROOT / "src/semantic/live_provider.py",
}
FORBIDDEN = (
    "read_dataset(\"inventory/",
    "read_dataset('inventory/",
    "ResourceGraph",
    "arg_client.query",
    "query_resources",
)


def test_identity_consumers_use_inventory_port_not_raw_acquisition() -> None:
    offenders: list[str] = []
    paths: list[Path] = []
    for entry in IDENTITY_CONSUMERS:
        paths.extend(entry.rglob("*.py") if entry.is_dir() else [entry])
    for path in paths:
        if path in EXCLUDED or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for marker in FORBIDDEN:
            if marker in text:
                offenders.append(f"{path.relative_to(ROOT)}: {marker}")
    assert not offenders, "raw identity acquisition in consumer: " + ", ".join(offenders)


def test_inventory_identity_consumers_are_explicitly_enumerated() -> None:
    assert {path.name for path in IDENTITY_CONSUMERS} >= {
        "api",
        "agent_queries.py",
        "operations",
        "semantic",
    }


# Request and onboarding consumers of the inventory read contract. The bounded
# local adapter and product reader live in src/intelligence/inventory and are
# deliberately outside this scan: only they may declare an incomplete cap.
CEILING_SCAN_ROOTS = (
    ROOT / "src/api",
    ROOT / "src/onboarding",
    ROOT / "src/operations",
    ROOT / "src/semantic",
    ROOT / "src/agents",
    ROOT / "src/mcp_server",
)
INVENTORY_READS = {
    "list_resources", "resources", "scan_resources", "iter_resources", "iter_scan_batches",
}
LIMIT_KEYWORDS = {"limit", "max_rows", "max_resources", "max_results", "batch_size"}
FIXED_CEILING_FLOOR = 10_000  # the removed pre-pagination ceiling
_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv, ast.Pow: operator.pow,
}


def _integer(node: ast.AST, constants: dict[str, int]) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, right = _integer(node.left, constants), _integer(node.right, constants)
        if left is not None and right is not None:
            try:
                return _OPERATORS[type(node.op)](left, right)
            except (ArithmeticError, ValueError):
                return None
    return None


def fixed_ceiling_calls(source: str) -> list[int]:
    """Return lines of inventory reads that pass a numeric full-estate limit.

    Integer literals (including digit separators), module constant aliases and
    arithmetic over them are resolved; comments and strings never match, and a
    variable page size is not a ceiling.
    """
    tree = ast.parse(source)
    constants: dict[str, int] = {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, ast.AnnAssign) and node.value else []
        )
        value = _integer(node.value, constants) if targets else None
        for target in targets:
            if isinstance(target, ast.Name) and value is not None:
                constants[target.id] = value
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if callee not in INVENTORY_READS:
            continue
        candidates = [kw.value for kw in node.keywords if kw.arg in LIMIT_KEYWORDS]
        candidates += node.args[1:]
        if any(
            (value := _integer(candidate, constants)) is not None and value >= FIXED_CEILING_FLOOR
            for candidate in candidates
        ):
            lines.append(node.lineno)
    return lines


@pytest.mark.parametrize(
    "source",
    [
        "port.list_resources(scope, limit=10000)",
        "port.list_resources(scope, limit=10_000)",
        "port.list_resources(scope, max_rows=5 * 10_000)",
        "CEILING = 50_000\nadapter.resources(scope, limit=CEILING)",
        "ALIAS = 25_000\nOTHER = ALIAS\nadapter.scan_resources(scope, batch_size=OTHER)",
        "adapter.iter_resources(scope, 12_000)",
    ],
)
def test_ceiling_detector_recognizes_equivalent_numeric_limits(source: str) -> None:
    assert fixed_ceiling_calls(source) == [source.count("\n") + 1]


@pytest.mark.parametrize(
    "source",
    [
        "# port.list_resources(scope, limit=10_000)",
        "text = 'port.list_resources(scope, limit=10_000)'",
        "port.list_resources(scope, limit=page.limit)",
        "port.list_resources(scope, limit=None)",
        "port.list_resources(scope, limit=500)",
        "port.other(scope, limit=50_000)",
    ],
)
def test_ceiling_detector_ignores_comments_page_sizes_and_other_calls(source: str) -> None:
    assert fixed_ceiling_calls(source) == []


def test_fixed_ceiling_consumers_are_rejected() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}:{line}"
        for entry in CEILING_SCAN_ROOTS
        for path in entry.rglob("*.py")
        if "__pycache__" not in path.parts
        for line in fixed_ceiling_calls(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "fixed full-estate inventory ceiling in consumer: " + ", ".join(offenders)
