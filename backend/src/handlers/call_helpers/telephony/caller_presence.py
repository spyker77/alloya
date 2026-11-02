from functools import cache
from pathlib import Path

import numpy as np
import onnxruntime as ort

HOP = 160
WINDOW = 512
BANDS = 16
LAGS = 41
REFERENCE_SAMPLES = WINDOW + (LAGS - 1) * HOP
CALLER_PRESENCE_THRESHOLD = 0.9286234045055733
CALLER_PRESENCE_MODEL = Path(__file__).parent / "assets" / "caller-presence.onnx"


@cache
def caller_presence_model() -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(CALLER_PRESENCE_MODEL), options, providers=["CPUExecutionProvider"])


class CallerFeatures:
    def __init__(self) -> None:
        self.mic = np.zeros(WINDOW, np.float32)
        self.reference_audio = np.zeros(REFERENCE_SAMPLES, np.float32)
        self.spectra = np.zeros((LAGS, BANDS), np.float32)
        self.energy = np.full((LAGS, 2), -12.0, np.float32)
        self.edges = np.unique(np.round(np.geomspace(2, WINDOW // 2, BANDS + 1)).astype(int))
        self.window = np.hanning(WINDOW)

    def spectrum(self, audio: np.ndarray) -> np.ndarray:
        power = abs(np.fft.rfft(audio * self.window)) ** 2 / WINDOW
        return np.array(
            [np.mean(power[a:b]) for a, b in zip(self.edges, self.edges[1:], strict=False)], dtype=np.float32
        )

    def reference(self, reference: np.ndarray) -> None:
        if len(reference) != HOP:
            raise ValueError("Caller reference requires a 20 ms frame")
        self.reference_audio[:-HOP] = self.reference_audio[HOP:]
        self.reference_audio[-HOP:] = reference
        self.spectra[1:] = self.spectra[:-1]
        self.spectra[0] = self.spectrum(self.reference_audio[-WINDOW:])
        self.energy[1:, 1] = self.energy[:-1, 1]
        self.energy[0, 1] = np.log10(np.mean(reference**2) + 1e-12)

    def observe(self, user: np.ndarray) -> np.ndarray:
        if len(user) != HOP:
            raise ValueError("Caller presence requires a 20 ms frame")
        self.mic[:-HOP] = self.mic[HOP:]
        self.mic[-HOP:] = user
        mic_power = self.spectrum(self.mic)
        ue = np.log10(np.mean(user**2) + 1e-12)
        re = self.energy[0, 1]
        self.energy[1:, 0] = self.energy[:-1, 0]
        self.energy[0, 0] = ue
        ulog = np.log10(mic_power + 1e-10)
        rlog = np.log10(self.spectra + 1e-10)
        dot = np.correlate(self.reference_audio, self.mic, mode="valid")
        power = np.r_[0.0, np.cumsum(self.reference_audio.astype(np.float64) ** 2)]
        norm = np.sqrt(np.maximum(power[WINDOW:] - power[:-WINDOW], 0) * np.dot(self.mic, self.mic)) + 1e-9
        correlations = abs(dot) / norm
        best_sample = int(correlations.argmax())
        lag = (REFERENCE_SAMPLES - WINDOW - best_sample) / HOP
        best_frame = min(LAGS - 1, round(lag))
        peaks = np.sort([values.max() for values in np.array_split(correlations, LAGS)])[-3:]
        flatness = np.exp(np.mean(np.log(mic_power + 1e-10))) / (np.mean(mic_power) + 1e-10)
        mic = np.r_[
            ulog,
            ue,
            flatness,
            np.mean(user[1:] * user[:-1] < 0),
            [ue - self.energy[i, 0] for i in (4, 8, 16, 32)],
        ]
        ref = np.r_[
            rlog[0],
            re,
            lag / 50,
            peaks,
            (ulog - ulog.mean()) - (rlog[best_frame] - rlog[best_frame].mean()),
            ue - self.energy[best_frame, 1],
            [re - self.energy[i, 1] for i in (4, 8, 16, 32)],
            np.log10(np.maximum(self.spectra, 1e-10).mean()),
        ]
        values = np.r_[mic, ref].astype(np.float32)
        scale = max(values[16], values[39], values[65])
        values[:17] -= scale
        values[23:40] -= scale
        values[65] -= scale
        return values


class CallerPresence:
    def __init__(self) -> None:
        self.session = caller_presence_model()
        self.features = CallerFeatures()

    def reference(self, pcm: bytes) -> None:
        self.features.reference(np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0)

    def observe(self, pcm: bytes) -> bool:
        user = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        probability = self.session.run(None, {"input": self.features.observe(user)[None, :]})[1][0, 1]
        return bool(probability >= CALLER_PRESENCE_THRESHOLD)
