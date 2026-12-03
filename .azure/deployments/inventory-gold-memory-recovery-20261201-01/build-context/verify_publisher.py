from __future__ import annotations

import contextlib
import io
import json
import os
import tracemalloc
from pathlib import Path
from unittest.mock import patch

from fabric.domain_refresh import _exposure_state_root, _report_fabric_progress
from fabric.sync_service import _exposure_gold_generation_id

datasets = {
    "silver_exposure_observations": [
        {
            "observation_id": "obs-b",
            "connection_id": "Connection-A",
            "source_family": "Defender",
            "payload_json": "snowman: \u2603",
            "ingestion_run_id": "ignored",
        },
        {
            "observation_id": "obs-a",
            "connection_id": "connection-a",
            "source_family": "defender",
            "nested": {"z": 1, "a": [True, None, 2.5]},
        },
    ],
    "gold_exposure_current": [{"current_key": "current-a", "value": "x\ny"}],
    "metadata_source_status": [
        {
            "connection_id": "CONNECTION-A",
            "source_family": "DEFENDER",
            "status": "succeeded",
            "timestamp": "ignored",
        },
        {
            "connection_id": "other",
            "source_family": "unrelated",
            "status": "excluded",
        },
    ],
}
expected = "exposure-gold-1cfe07bb934bb01ad8fb6fd5"
assert _exposure_gold_generation_id("source-\u00e9", datasets) == expected
datasets["silver_exposure_observations"].reverse()
datasets["metadata_source_status"][0]["timestamp"] = "changed"
datasets["metadata_source_status"].pop()
assert _exposure_gold_generation_id("source-\u00e9", datasets) == expected

rows = [
    {"observation_id": str(index), "payload_json": "x" * 8192}
    for index in range(2000)
]
tracemalloc.start()
_exposure_gold_generation_id("source", {"silver_exposure_observations": rows})
_, peak = tracemalloc.get_traced_memory()
tracemalloc.stop()
assert peak < 8 * 1024 * 1024, peak

progress = io.StringIO()
with contextlib.redirect_stderr(progress):
    _report_fabric_progress(
        {"stage": "gold_staging", "status": "started", "private": "omit"}
    )
assert json.loads(progress.getvalue()) == {
    "stage": "gold_staging",
    "status": "started",
}
with patch.dict(os.environ, {"AIOPS_HOME": "/tmp/shared-state"}):
    assert _exposure_state_root() == "/tmp/shared-state"
with patch.dict(os.environ, {"AIOPS_HOME": ""}):
    assert _exposure_state_root() == str(Path.home() / ".aiops")
print("Publisher canonical identity, bounded memory, progress, and pointer-root checks passed")
