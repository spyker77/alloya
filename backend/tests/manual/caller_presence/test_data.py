import numpy as np
import pytest

from ._data import digest, load_sources, read_asset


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
