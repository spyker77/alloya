import numpy as np
import pytest

from ._data import compose_validation, digest, load_sources, read_asset


def test_audio_manifest_rejects_changed_source(tmp_path):
    raw = np.arange(160, dtype="<i2").tobytes()
    (tmp_path / "source.pcm").write_bytes(raw)
    source = {
        "id": "caller",
        "path": "source.pcm",
        "sha256": digest(raw),
        "rate": 8000,
        "resampled_sha256": digest(raw),
    }
    assert np.array_equal(load_sources(tmp_path, [source])["caller"], np.arange(160, dtype=np.float32) / 32768)
    (tmp_path / "source.pcm").write_bytes(bytes(len(raw)))
    with pytest.raises(ValueError, match="hash mismatch"):
        load_sources(tmp_path, [source])
    with pytest.raises(ValueError, match="within the data root"):
        read_asset(tmp_path, {"path": "../source.pcm", "sha256": digest(raw)})


def test_changed_resampling_cannot_silently_redefine_the_bank(tmp_path):
    raw = np.arange(160, dtype="<i2").tobytes()
    (tmp_path / "source.pcm").write_bytes(raw)
    source = {
        "id": "caller",
        "path": "source.pcm",
        "sha256": digest(raw),
        "rate": 8000,
        "resampled_sha256": digest(b""),
    }
    with pytest.raises(ValueError, match="Resampled source mismatch"):
        load_sources(tmp_path, [source])


def test_channel_changes_transform_the_whole_input_without_changing_caller_timing():
    caller = np.full(8000, 0.25, np.float32)
    sources = {"caller": caller, "reference": np.sin(np.arange(8000) * 0.2).astype(np.float32) * 0.2}
    recipe = {
        "samples": 48000,
        "caller_start_sample": 8000,
        "reference_gap_samples": 0,
        "reference_gain": 0.65,
        "clear_intervals": [],
        "echo_taps": [[640, 1]],
        "echo_gain": 0.18,
        "gain_switch_sample": 16000,
        "gain_after": 1,
        "caller_gain": 1,
    }
    row = {"source_id": "caller", "reference_source_id": "reference", "composition": recipe}
    original, reference, intervals = compose_validation(row, sources)
    recipe["echo_path_changes"] = [{"start_sample": 16000, "end_sample": 48000, "taps": [[1600, 0.5]]}]
    changed, unchanged, labels = compose_validation(row, sources)
    assert changed[:32000] == original[:32000]
    assert changed[32000:] != original[32000:]
    assert unchanged == reference and labels == intervals
    recipe["input_segments"] = [
        {"start_sample": 0, "end_sample": 12000, "gain": 3, "clip_amplitude": 0.08, "codec": "ulaw"},
        {"start_sample": 12000, "end_sample": 48000, "gain": 3, "clip_amplitude": 0.08, "codec": "alaw"},
    ]
    changed, unchanged, labels = compose_validation(row, sources)
    assert len(changed) == len(original)
    assert unchanged == reference and labels == intervals
    samples = np.frombuffer(changed, "<i2").astype(np.float32) / 32768
    assert np.max(np.abs(samples)) < 0.085
    assert np.min(samples[8000:16000]) > 0.07
    recipe["input_segments"][1]["codec"] = "unknown"
    with pytest.raises(ValueError, match="Unknown validation codec"):
        compose_validation(row, sources)
