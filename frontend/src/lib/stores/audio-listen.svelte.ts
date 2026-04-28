import { browser } from '$app/environment';
import { getListenWebSocketUrl, getToken } from '$lib/api/client';
import { APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX, LIVE_CALL_SAMPLE_RATE } from '$lib/constants';
import { PCMPlayer } from '$lib/utils/pcm-player';

type ListenStatus = 'disconnected' | 'connecting' | 'connected';

type ListenEvent =
	| { type: 'listening_started'; call_id: string }
	| { type: 'audio'; audio: string }
	| { type: 'call_ended' };

/**
 * Manages a WebSocket connection for listening to live call audio.
 * Creates a dedicated per-call connection to /api/live/ws/listen/{callId}.
 */
export class AudioListenStore {
	#status = $state<ListenStatus>('disconnected');
	#volume = $state(0.8);
	#player: PCMPlayer | null = null;
	#ws: WebSocket | null = null;

	get status() {
		return this.#status;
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

		const wsUrl = getListenWebSocketUrl(callId);
		const token = getToken();

		this.#ws = new WebSocket(wsUrl, token ? [`${TOKEN_SUBPROTOCOL_PREFIX}${token}`, APP_SUBPROTOCOL] : []);

		this.#ws.onopen = () => {
			this.#status = 'connected';
			this.#player = new PCMPlayer({ sampleRate: LIVE_CALL_SAMPLE_RATE });
			this.#player.volume = this.#volume;
		};

		this.#ws.onmessage = (event) => {
			try {
				const data: ListenEvent = JSON.parse(event.data);

				if (data.type === 'audio' && this.#player) {
					this.#player.play(data.audio);
				} else if (data.type === 'call_ended') {
					this.disconnect();
				}
			} catch (e) {
				console.error('[AudioListen] Failed to parse message:', e);
			}
		};

		this.#ws.onerror = () => {
			this.disconnect();
		};

		this.#ws.onclose = () => {
			this.#status = 'disconnected';
			this.#ws = null;
		};
	}

	disconnect() {
		this.#player?.destroy();
		this.#player = null;

		if (this.#ws) {
			// Detach handlers before closing to prevent ghost callbacks
			// (e.g., old onclose firing after a new connection is established).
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
