export class AmplitudeMeter {
	amplitude = $state(0);

	#analyser: AnalyserNode | null = null;
	#buffer: Uint8Array<ArrayBuffer> | null = null;
	#raf = 0;

	// Lazily builds the analyser and wires it to the context destination (once). Connect sources to it.
	analyser(ctx: AudioContext): AnalyserNode {
		if (!this.#analyser) {
			this.#analyser = ctx.createAnalyser();
			this.#analyser.fftSize = 256;
			this.#buffer = new Uint8Array(new ArrayBuffer(this.#analyser.fftSize));
			this.#analyser.connect(ctx.destination);
		}
		return this.#analyser;
	}

	start(): void {
		if (this.#raf) return;
		const tick = () => {
			this.#raf = requestAnimationFrame(tick);
			if (!this.#analyser || !this.#buffer) return;
			this.#analyser.getByteTimeDomainData(this.#buffer);
			let sum = 0;
			for (const v of this.#buffer) {
				const centered = (v - 128) / 128;
				sum += centered * centered;
			}
			const rms = Math.sqrt(sum / this.#buffer.length);
			const target = Math.min(1, rms * 3.2); // scale quiet speech into a visible range
			this.amplitude += (target - this.amplitude) * 0.4;
		};
		this.#raf = requestAnimationFrame(tick);
	}

	stop(): void {
		if (this.#raf) cancelAnimationFrame(this.#raf);
		this.#raf = 0;
		this.amplitude = 0;
	}

	destroy(): void {
		this.stop();
		this.#analyser?.disconnect();
		this.#analyser = null;
		this.#buffer = null;
	}
}
