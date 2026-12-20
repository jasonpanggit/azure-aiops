from __future__ import annotations

import pytest

from storage.root_identity import capability_roots_overlap


@pytest.mark.parametrize(
    ("left", "right", "overlap"),
    [
        ("/tmp/capability", "/tmp/capability/child", True),
        ("/tmp/capability/child", "/tmp/capability", True),
        ("/tmp/capability", "/tmp/capability-other", False),
        ("/", "/tmp/capability", True),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfs://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state/dispatch",
            True,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/st%61te/dispatch",
            True,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state%252Fdispatch",
            True,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://worksp%61ce@onelake.dfs.fabric.microsoft.com/lake/Files/state/dispatch",
            True,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://worksp%61ce@onelake.dfs.fabric.microsoft.com/lake/Files/state/%2e%2e/sibling",
            True,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/sibling/%2e%2e/state/dispatch",
            True,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state2",
            False,
        ),
        (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state%32",
            False,
        ),
        (
            "abfss://workspace-a@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            "abfss://workspace-b@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            False,
        ),
        (
            "/tmp/capability",
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state",
            False,
        ),
    ],
)
def test_capability_root_overlap_respects_storage_and_path_boundaries(
    left: str, right: str, overlap: bool
) -> None:
    assert capability_roots_overlap(left, right) is overlap
    assert capability_roots_overlap(right, left) is overlap


def test_capability_root_overlap_resolves_local_symlinks(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(root)
    assert capability_roots_overlap(str(root), str(link / "child"))
