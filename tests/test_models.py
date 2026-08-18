from __future__ import annotations

import pytest
from pydantic import ValidationError

from cxo.models import StageBaseline


def test_usage_may_be_unknown() -> None:
    record = StageBaseline(project="demo", stage_id="M1", objective="Test")
    assert record.usage.credits is None
    assert record.execution.model is None


def test_negative_tokens_rejected() -> None:
    with pytest.raises(ValidationError):
        StageBaseline(
            project="demo",
            stage_id="M1",
            objective="Test",
            usage={"input_tokens": -1},
        )
