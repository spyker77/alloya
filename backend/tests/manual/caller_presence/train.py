import argparse
import importlib.metadata
import json
import platform
from pathlib import Path

import numpy as np

from src.handlers.call_helpers.telephony import caller_presence

from ._data import digest, training_data

PACKAGES = ("numpy", "scikit-learn", "scipy", "threadpoolctl", "onnx", "onnxruntime", "skl2onnx", "soxr")


def validate_serving_recipe(recipe: dict) -> None:
    if recipe["threshold"] != caller_presence.CALLER_PRESENCE_THRESHOLD:
        raise ValueError("Recipe threshold differs from serving")
    if recipe["expected_onnx_sha256"] != digest(caller_presence.CALLER_PRESENCE_MODEL.read_bytes()):
        raise ValueError("Recipe model differs from serving")


def export(model, name: str) -> bytes:
    import skl2onnx.common._container as container  # noqa: PLC0415
    from skl2onnx import convert_sklearn  # noqa: PLC0415
    from skl2onnx.common.data_types import FloatTensorType  # noqa: PLC0415

    original = container.make_node

    def make_node(*args, **attributes):
        for key, value in attributes.items():
            if isinstance(value, list):
                attributes[key] = [int(item) if isinstance(item, bool | np.bool_) else item for item in value]
        return original(*args, **attributes)

    container.make_node = make_node
    try:
        converted = convert_sklearn(
            model,
            name=name,
            initial_types=[("input", FloatTensorType([None, 66]))],
            options={id(model): {"zipmap": False}},
            target_opset=17,
        )
        return converted.SerializeToString()
    finally:
        container.make_node = original


def run(manifest: Path, data_root: Path, output: Path) -> dict:
    import onnxruntime as ort  # noqa: PLC0415
    from sklearn.ensemble import HistGradientBoostingClassifier  # noqa: PLC0415
    from threadpoolctl import threadpool_limits  # noqa: PLC0415

    output.mkdir(parents=True, exist_ok=False)
    raw = manifest.read_bytes()
    recipe = json.loads(raw)
    if recipe["version"] != 1:
        raise ValueError("Unsupported acoustic recipe")
    validate_serving_recipe(recipe)
    dependencies = {name: importlib.metadata.version(name) for name in PACKAGES}
    if dependencies != recipe["dependencies"] or platform.python_version() != recipe["python"]:
        raise ValueError("Use the recipe's pinned training environment")
    x, y, weights = training_data(data_root, recipe)
    print(f"Training from {len(recipe['sources'])} sources, {len(x)} frames", flush=True)
    with threadpool_limits(limits=1):
        model = HistGradientBoostingClassifier(**recipe["model"]).fit(x, y, sample_weight=weights)
        exported = export(model, recipe["export_graph_name"])
        (output / "caller-presence.onnx").write_bytes(exported)
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        session = ort.InferenceSession(exported, options, providers=["CPUExecutionProvider"])
        expected = model.predict_proba(x)[:, 1]
        actual = session.run(None, {"input": x})[1][:, 1]
    threshold = recipe["threshold"]
    disagreements = int(np.sum((expected >= threshold) != (actual >= threshold)))
    report = {
        "recipe_sha256": digest(raw),
        "feature_source_sha256": digest(Path(caller_presence.__file__).read_bytes()),
        "dependencies": dependencies,
        "python": platform.python_version(),
        "training_frames": len(x),
        "training_matrix_sha256": digest(x.tobytes()),
        "labels_sha256": digest(y.tobytes()),
        "weights_sha256": digest(weights.tobytes()),
        "threshold": threshold,
        "onnx_sha256": digest(exported),
        "reproduces_expected_onnx": digest(exported) == recipe["expected_onnx_sha256"],
        "threshold_disagreements": disagreements,
        "max_probability_error": float(np.max(abs(expected - actual))),
    }
    (output / "recipe.json").write_bytes(raw)
    (output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    if disagreements or not report["reproduces_expected_onnx"]:
        raise ValueError("Retained model reproduction failed; keep outputs for diagnosis")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.manifest, args.data_root, args.output), indent=2))


if __name__ == "__main__":
    main()
