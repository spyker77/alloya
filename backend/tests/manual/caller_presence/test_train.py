import json
from pathlib import Path

import pytest

from .train import validate_serving_recipe


def test_reproduction_cannot_ignore_serving_model_or_threshold_drift():
    recipe = json.loads(Path(__file__).with_name("training.json").read_text())
    validate_serving_recipe(recipe)
    for changed in ({"threshold": 0.5}, {"expected_onnx_sha256": "0" * 64}):
        with pytest.raises(ValueError, match="differs from serving"):
            validate_serving_recipe(recipe | changed)
