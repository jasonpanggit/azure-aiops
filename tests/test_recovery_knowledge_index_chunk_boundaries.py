from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest


def _index_chunker():
    script = (
        Path(__file__).resolve().parents[1]
        / "infra/scripts/create-foundry-knowledge-index.sh"
    ).read_text(encoding="utf-8")
    embedded_python = script.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    tree = ast.parse(embedded_python)
    size = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "CHUNK_SIZE" for target in node.targets)
    )
    chunk = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "chunk"
    )
    namespace = {"re": re}
    # Execute only the chunk definition and its size, not the script's network operations.
    exec(compile(ast.Module(body=[size, chunk], type_ignores=[]), "<knowledge-index>", "exec"), namespace)  # noqa: S102
    return namespace["chunk"]


def test_paragraphs_at_limit_stay_together_and_next_paragraph_starts_new_chunk() -> None:
    first, second, third = "a" * 999, "b" * 999, "last"

    assert _index_chunker()(f"{first}\n\n{second}\n\n{third}") == [
        f"{first}\n\n{second}",
        third,
    ]


def test_oversized_paragraph_is_preserved_without_splitting() -> None:
    paragraph = "a" * 2001

    assert _index_chunker()(f"before\n\n{paragraph}\n\nafter") == [
        "before",
        paragraph,
        "after",
    ]


@pytest.mark.parametrize("text", ["", " \n\n "])
def test_empty_or_whitespace_document_preserves_original_fallback(text: str) -> None:
    assert _index_chunker()(text) == [text]
