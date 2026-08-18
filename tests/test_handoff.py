from __future__ import annotations

from pathlib import Path

from cxo.handoff import render_handoff, write_handoff
from cxo.models import StageBaseline


def test_render_handoff_preserves_unknowns() -> None:
    record = StageBaseline(
        project="demo",
        stage_id="M3",
        objective="Create a compact handoff",
        status="PASS",
        verification={"tests": "4 passed"},
        decisions=["Use deterministic rendering."],
    )
    text = render_handoff(record)
    assert "# CXO Handoff" in text
    assert "**Stage:** M3" in text
    assert "- Tests: 4 passed" in text
    assert "- Model: unknown" in text
    assert "Use deterministic rendering." in text


def test_write_handoff(tmp_path: Path) -> None:
    record = StageBaseline(project="demo", stage_id="M4", objective="Write file")
    target = tmp_path / "handoffs" / "M4.md"
    written = write_handoff(record, target)
    assert written == target
    assert target.exists()
    assert "**Stage:** M4" in target.read_text(encoding="utf-8")
