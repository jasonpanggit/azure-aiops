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
RED = "WAVE0_RED: inventory query adapter not implemented"
FULL_SCAN_FUNCTIONS = {
    ROOT / "src/onboarding/agent_queries.py": {"_servers"},
    ROOT / "src/onboarding/ingestion_service.py": {"_identity_rows_from_inventory"},
    ROOT / "src/onboarding/inventory_read_adapter.py": {"resources"},
}


def _numeric_literal(node: ast.AST, aliases: dict[str, int | float] | None = None) -> int | float | None:
    aliases = aliases or {}
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _numeric_literal(node.operand, aliases)
        if value is not None:
            return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp):
        operations = {
            ast.Add: operator.add,
            ast.Sub: operator.sub,
            ast.Mult: operator.mul,
            ast.FloorDiv: operator.floordiv,
            ast.Div: operator.truediv,
            ast.Pow: operator.pow,
        }
        operation = operations.get(type(node.op))
        left, right = _numeric_literal(node.left, aliases), _numeric_literal(node.right, aliases)
        if (
            operation is not None
            and left is not None
            and right is not None
            and abs(left) <= 1_000_000
            and abs(right) <= 1_000_000
            and (right != 0 or not isinstance(node.op, (ast.Div, ast.FloorDiv)))
            and (
                not isinstance(node.op, ast.Pow)
                or isinstance(right, int) and 0 <= right <= 6
            )
        ):
            return operation(left, right)
    return None


def _fixed_ceiling_lines(
    source: str, *, full_scan_functions: frozenset[str] = frozenset()
) -> list[int]:
    tree = ast.parse(source)
    aliases: dict[str, int | float] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = _numeric_literal(node.value, aliases) if node.value is not None else None
            if value is not None:
                for target in targets:
                    if isinstance(target, ast.Name):
                        aliases[target.id] = value
    full_scan_calls = {
        id(call)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in full_scan_functions
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
    }

    def is_ceiling(value: ast.AST, call: ast.Call) -> bool:
        numeric = _numeric_literal(value, aliases)
        return numeric is not None and (
            numeric >= 10_000 or (id(call) in full_scan_calls and numeric > 0)
        )

    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"list_resources", "resources"}
        and (
            any(
                keyword.arg == "limit" and is_ceiling(keyword.value, node)
                for keyword in node.keywords
            )
            or (
                len(node.args) > (4 if node.func.attr == "list_resources" else 2)
                and is_ceiling(
                    node.args[4 if node.func.attr == "list_resources" else 2], node
                )
            )
        )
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


def test_fixed_ceiling_detection_uses_numeric_expressions_not_comments() -> None:
    source = (
        "# client.list_resources(limit=10_000)\n"
        "client.list_resources(limit=0x2710)\n"
        "client.resources(limit=10 * 1000)\n"
        "client.list_resources(limit=1e4)\n"
        "client.list_resources(limit=10 ** 4)\n"
        "client.resources(limit=10000 + 0)\n"
        "other.fetch(limit=10000)\n"
        "CAP = 5 * 2000\n"
        "client.list_resources(limit=CAP)\n"
        "client.resources(scope, 0, CAP)\n"
        "client.list_resources(scope, None, None, 0, CAP)\n"
        "client.list_resources(limit=25_001)\n"
        "client.list_resources(limit=5)\n"
        "def _identity_rows_from_inventory():\n"
        "    client.list_resources(limit=500)\n"
        "    client.resources(limit=CAP)\n"
    )
    assert _fixed_ceiling_lines(
        source, full_scan_functions=frozenset({"_identity_rows_from_inventory"})
    ) == [2, 3, 4, 5, 6, 9, 10, 11, 12, 15, 16]


def test_fixed_ceiling_consumers_are_rejected() -> None:
    offenders = []
    for path in (ROOT / "src").rglob("*.py"):
        for line in _fixed_ceiling_lines(
            path.read_text(encoding="utf-8"),
            full_scan_functions=frozenset(FULL_SCAN_FUNCTIONS.get(path, ())),
        ):
            offenders.append(f"{path.relative_to(ROOT)}:{line}")
    if offenders:
        print("Fixed inventory estate ceilings: " + ", ".join(sorted(offenders)))
        pytest.fail(RED)
