import { browser } from '$app/environment';
import { getListenWebSocketUrl, getToken } from '$lib/api/client';
import {
	APP_SUBPROTOCOL,
	TOKEN_SUBPROTOCOL_PREFIX,
	LIVE_CALL_SAMPLE_RATE,
	LIVE_STREAM_UNAVAILABLE_CODE,
	WS_CLOSE_AUTH_FAILED,
	WS_CLOSE_INTERNAL_ERROR
} from '$lib/constants';
import * as m from '$lib/i18n/messages-dashboard';
import * as ms from '$lib/i18n/messages-shared';
import { PCMPlayer } from '$lib/utils/pcm-player';

type ListenStatus = 'disconnected' | 'connecting' | 'connected';

type ListenEvent =
	{ type: 'listening_started'; call_id: string } | { type: 'audio'; audio: string } | { type: 'call_ended' };

export class AudioListenStore {
	#status = $state<ListenStatus>('disconnected');
	#volume = $state(0.8);
	#player: PCMPlayer | null = null;
	#ws: WebSocket | null = null;
	#error = $state<string | null>(null);

	get status() {
		return this.#status;
	}

	get error() {
		return this.#error;
	}

	get isListening() {
		return this.#status === 'connected';
	}

	get volume() {
		return this.#volume;
	}

	set volume(v: number) {
		this.#volume = Math.max(0, Math.min(1, v));
		if (this.#player) {
			this.#player.volume = this.#volume;
		}
	}

	connect(callId: string) {
		if (!browser) return;

		this.disconnect();
		this.#status = 'connecting';
		this.#error = null;

		const wsUrl = getListenWebSocketUrl(callId);
		const token = getToken();

		this.#ws = new WebSocket(wsUrl, token ? [`${TOKEN_SUBPROTOCOL_PREFIX}${token}`, APP_SUBPROTOCOL] : []);

		this.#ws.onopen = () => {};

		this.#ws.onmessage = (event) => {
			try {
				const data: ListenEvent = JSON.parse(event.data);

				if (data.type === 'listening_started') {
					this.#status = 'connected';
					this.#player = new PCMPlayer({ sampleRate: LIVE_CALL_SAMPLE_RATE });
					this.#player.volume = this.#volume;
					return;
				}

				if (data.type === 'audio' && this.#player) {
					this.#player.play(data.audio);
				} else if (data.type === 'call_ended') {
					const drainMs = (this.#player?.remainingPlaybackSeconds ?? 0) * 1000;
					if (drainMs > 50) {
						setTimeout(() => this.disconnect(), drainMs + 150);
					} else {
						this.disconnect();
					}
				}
			} catch (e) {
				console.error('[AudioListen] Failed to parse message:', e);
			}
		};

		this.#ws.onerror = () => {
			this.#error = ms.errors_connectionerror();
		};

		this.#ws.onclose = (event) => {
			this.#player?.destroy();
			this.#player = null;
			this.#ws = null;
			this.#status = 'disconnected';

			if (event.code === LIVE_STREAM_UNAVAILABLE_CODE || event.code === WS_CLOSE_INTERNAL_ERROR) {
				this.#error = m.live_listenunavailable();
			} else if (event.code === WS_CLOSE_AUTH_FAILED) {
				this.#error = ms.auth_sessionexpired();
			}
		};
	}

	disconnect() {
		this.#player?.destroy();
		this.#player = null;

		if (this.#ws) {
			this.#ws.onopen = null;
			this.#ws.onmessage = null;
			this.#ws.onerror = null;
			this.#ws.onclose = null;
			this.#ws.close(1000);
			this.#ws = null;
		}

		this.#status = 'disconnected';
	}
}
