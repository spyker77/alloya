/**
 * AudioWorkletProcessor for capturing microphone input,
 * resampling to 24kHz, and encoding as PCM16 base64.
 */
class AudioCaptureProcessor extends AudioWorkletProcessor {
	constructor() {
		super();
		this._buffer = new Float32Array(0);
	}

	process(inputs) {
		const input = inputs[0];
		if (!input || !input[0]) return true;

		const inputData = input[0];
		const inputSampleRate = sampleRate; // global from AudioWorkletGlobalScope
		const targetSampleRate = 24000;

		// Resample if needed
		let outputData;
		if (inputSampleRate !== targetSampleRate) {
			const ratio = inputSampleRate / targetSampleRate;
			const outputLength = Math.round(inputData.length / ratio);
			outputData = new Float32Array(outputLength);

			// Linear interpolation resampling
			for (let i = 0; i < outputLength; i++) {
				const srcIndex = i * ratio;
				const srcIndexFloor = Math.floor(srcIndex);
				const srcIndexCeil = Math.min(srcIndexFloor + 1, inputData.length - 1);
				const t = srcIndex - srcIndexFloor;
				outputData[i] = inputData[srcIndexFloor] * (1 - t) + inputData[srcIndexCeil] * t;
			}
		} else {
			outputData = inputData;
		}

		// Convert Float32 to Int16
		const pcm16 = new Int16Array(outputData.length);
		for (let i = 0; i < outputData.length; i++) {
			pcm16[i] = Math.max(-32768, Math.min(32767, Math.floor(outputData[i] * 32768)));
		}

		// Send PCM16 buffer to main thread
		this.port.postMessage(pcm16.buffer, [pcm16.buffer]);

		return true;
	}
}

registerProcessor('audio-capture-processor', AudioCaptureProcessor);
