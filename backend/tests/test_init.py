import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
IMPORT_CHECK = """
import builtins
import importlib
import os
import sys

original_import = builtins.__import__
observed = []

def checked_import(name, *args, **kwargs):
    if name == 'onnxruntime':
        assert os.environ.get('ORT_DISABLE_TELEMETRY') == '1', 'telemetry enabled before ONNX import'
        observed.append(name)
    return original_import(name, *args, **kwargs)

builtins.__import__ = checked_import
for module in sys.argv[1:]:
    importlib.import_module(module)
assert len(observed) == 2
assert 'CPUExecutionProvider' in sys.modules['onnxruntime'].get_available_providers()
"""


@pytest.mark.parametrize("inherited", [None, "0", "1"])
@pytest.mark.parametrize("reverse", [False, True], ids=["eou-first", "speech-gate-first"])
def test_native_inference_imports_disable_telemetry_before_loading_onnx(inherited, reverse):
    environment = os.environ.copy()
    environment.pop("ORT_DISABLE_TELEMETRY", None)
    if inherited is not None:
        environment["ORT_DISABLE_TELEMETRY"] = inherited
    modules = ["src.ai.eou.detector", "src.handlers.call_helpers.speech_gate"]
    if reverse:
        modules.reverse()
    result = subprocess.run(
        [sys.executable, "-c", IMPORT_CHECK, *modules],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stdout + result.stderr
