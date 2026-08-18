from __future__ import annotations

from pathlib import Path

from cxo.database import counts, import_baseline, initialize_database
from cxo.models import StageBaseline


def test_initialize_and_import_baseline(tmp_path: Path) -> None:
    db = tmp_path / "cxo.sqlite"
    initialize_database(db)
    assert counts(db) == {"projects": 0, "stages": 0, "runs": 0, "procedures": 0}

    record = StageBaseline(
        project="demo",
        stage_id="M1",
        objective="Add a deterministic parser",
        status="PASS",
        start_commit="abc",
        end_commit="def",
        changed_files_count=1,
    )
    import_baseline(db, record)
    assert counts(db) == {"projects": 1, "stages": 1, "runs": 1, "procedures": 0}

    # Importing the same stage updates it rather than duplicating it.
    import_baseline(db, record)
    assert counts(db) == {"projects": 1, "stages": 1, "runs": 1, "procedures": 0}


def test_load_stage_baseline_round_trip(tmp_path: Path) -> None:
    from cxo.database import get_stage_baseline

    db = tmp_path / "cxo.sqlite"
    initialize_database(db)
    record = StageBaseline(
        project="demo",
        stage_id="M2",
        objective="Verify handoff storage",
        status="PASS",
        verification={"tests": "7 passed", "quality_gates": ["ruff passed"]},
        decisions=["Keep deterministic output."],
        open_questions=["Telemetry unavailable."],
    )
    import_baseline(db, record)
    loaded = get_stage_baseline(db, "M2")
    assert loaded is not None
    assert loaded.stage_id == "M2"
    assert loaded.verification.tests == "7 passed"
    assert loaded.decisions == ["Keep deterministic output."]
    assert loaded.usage.credits is None
