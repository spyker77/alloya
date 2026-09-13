import { browser } from '$app/environment';
import { closeSocket, openSocket } from '$lib/utils/socket';
import { getLiveWebSocketUrl, getToken, tryRefresh } from '$lib/api/client';
import * as m from '$lib/i18n/messages-shared';
import {
	MAX_RECONNECT_ATTEMPTS,
	BASE_RECONNECT_DELAY_MS,
	MAX_RECONNECT_DELAY_MS,
	WS_HEARTBEAT_INTERVAL_MS,
	WS_CLOSE_AUTH_FAILED
} from '$lib/constants';
import type { SpeakerType } from '$lib/constants';
import type { ActionOutcome } from '$lib/api/generated';

export type WebSocketEvent =
	| {
			type: 'call_started';
			call_id: string;
			data: {
				called_number: string;
				outgoing_number?: string | null;
				direction: string;
				status?: string;
				assistant_id?: string;
				started_at?: string;
				messages?: Array<{
					speaker: SpeakerType;
					kind: string;
					time: string;
					message: string;
					interrupted?: boolean;
					sequence?: number | null;
					created_at?: string | null;
					updated_at?: string | null;
					audio_offset_ms?: number | null;
					action_outcome?: ActionOutcome | null;
				}>;
			};
			timestamp: string;
	  }
	| {
			type: 'transcript_update';
			call_id: string;
			message: {
				speaker: SpeakerType;
				kind: string;
				time: string;
				message: string;
				interrupted?: boolean;
				audio_offset_ms?: number | null;
				replaces_open_turn?: boolean;
				sequence?: number | null;
				created_at?: string | null;
				updated_at?: string | null;
				action_outcome?: ActionOutcome | null;
			};
			timestamp: string;
	  }
	| {
			type: 'call_ended';
			call_id: string;
			data: {
				duration?: number;
				status?: string;
				billed_cost?: number;
				currency?: string;
				error?: string;
				summary?: string;
				sentiment?: string;
				sentiment_score?: number;
				mood_curve?: Array<{ score: number; caller_turn_index: number }>;
				outcome?: string;
				recording_peaks?: number[];
				recording_duration?: number;
			};
			timestamp: string;
	  }
	| {
			type: 'call_status_update';
			call_id: string;
			data: {
				billed_cost?: number;
				currency?: string;
			};
			timestamp: string;
	  }
	| {
			type: 'active_calls';
			calls: Array<{ call_id: string; [key: string]: unknown }>;
			timestamp: string;
	  }
	| {
			type: 'document_ready';
			document_id: string;
			filename: string;
			timestamp: string;
	  }
	| {
			type: 'document_failed';
			document_id: string;
			filename: string;
			error: string;
			timestamp: string;
	  }
	| {
			type: 'whisper_availability';
			call_id: string;
			available: boolean;
			timestamp: string;
	  }
	| {
			type: 'ping' | 'pong';
			timestamp: string;
	  }
	| {
			type: 'reconnected';
			timestamp: string;
	  }
	| {
			type: 'call_snapshot';
			call_id: string;
			call: import('$lib/api/generated').CallResponse | null;
			found: boolean;
			timestamp: string;
	  }
	| {
			type: 'phone_status_changed';
			phone_id: string;
			status: string;
			timestamp: string;
	  };

export type ConnectionStatus = 'disconnected' | 'connecting' | 'connected' | 'error';

class WebSocketStore {
	#status = $state<ConnectionStatus>('disconnected');
	#error = $state<string | null>(null);
	#reconnectAttempts = $state(0);
	#authRefreshAttempted = false;
	#sessionEstablished = false;

	#ws: WebSocket | null = null;
	#reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
	#heartbeatInterval: ReturnType<typeof setInterval> | null = null;
	#maxReconnectAttempts = MAX_RECONNECT_ATTEMPTS;
	#eventHandlers = new Map<string, Array<(event: WebSocketEvent) => void>>();
	#hasConnectedBefore = false;
	#recoveryListenersBound = false;
	#wantsConnection = false;

	get status() {
		return this.#status;
	}

	get error() {
		return this.#error;
	}

	get isConnected() {
		return this.#status === 'connected';
	}

	connect() {
		this.#wantsConnection = true;
		this.#bindRecoveryListeners();
		this.#reconnectAttempts = 0;
		this.#attemptConnect();
	}

	#bindRecoveryListeners() {
		if (!browser || this.#recoveryListenersBound) return;
		this.#recoveryListenersBound = true;
		const resume = () => {
			if (!this.#wantsConnection || this.#ws || this.#status === 'connecting') return;
			if (document.visibilityState === 'hidden') return;
			this.#reconnectAttempts = 0;
			this.#attemptConnect();
		};
		window.addEventListener('online', resume);
		document.addEventListener('visibilitychange', resume);
	}

	#attemptConnect() {
		if (!browser) return;
		if (this.#ws || this.#status === 'connecting') return;

		const token = getToken();
		if (!token) {
			this.#status = 'error';
			this.#error = m.auth_sessionexpired();
			return;
		}

		this.#status = 'connecting';

		try {
			this.#ws = openSocket(getLiveWebSocketUrl(), token);

			this.#ws.onopen = () => {
				this.#status = 'connected';
				this.#error = null;
				this.#startHeartbeat();
			};

			this.#ws.onmessage = (event) => {
				try {
					const data: WebSocketEvent = JSON.parse(event.data);
					if (data.type === 'active_calls') this.#onSessionEstablished();
					const handlers = this.#eventHandlers.get(data.type) || [];
					handlers.forEach((handler) => handler(data));
				} catch (e) {
					console.error('[WebSocket] Failed to parse message:', e);
				}
			};

			this.#ws.onerror = () => {
				this.#status = 'error';
				this.#error = m.errors_connectionerror();
			};

			this.#ws.onclose = (event) => {
				this.#stopHeartbeat();
				this.#status = 'disconnected';
				this.#ws = null;
				this.#sessionEstablished = false;

				if (event.code === WS_CLOSE_AUTH_FAILED) {
					if (this.#authRefreshAttempted) {
						this.#status = 'error';
						this.#error = m.auth_sessionexpired();
						return;
					}
					this.#authRefreshAttempted = true;
					tryRefresh()
						.then((refreshed: boolean) => {
							if (refreshed) {
								this.#attemptConnect();
							} else if (getToken() === null) {
								this.#status = 'error';
								this.#error = m.auth_sessionexpired();
							} else {
								this.#scheduleReconnect();
							}
						})
						.catch(() => this.#scheduleReconnect());
					return;
				}

				if (event.code !== 1000) {
					this.#scheduleReconnect();
				}
			};
		} catch (e) {
			console.error('[WebSocket] Failed to create connection:', e);
			this.#status = 'error';
			this.#error = m.errors_networkconnect();
		}
	}

	#onSessionEstablished() {
		if (this.#sessionEstablished) return;
		this.#sessionEstablished = true;
		this.#authRefreshAttempted = false;
		this.#reconnectAttempts = 0;

		const isReconnect = this.#hasConnectedBefore;
		this.#hasConnectedBefore = true;
		if (!isReconnect) return;

		const handlers = this.#eventHandlers.get('reconnected') || [];
		const event: WebSocketEvent = { type: 'reconnected', timestamp: new Date().toISOString() };
		handlers.forEach((handler, i) => {
			setTimeout(() => handler(event), i * 100);
		});
	}

	#scheduleReconnect() {
		if (!this.#wantsConnection) return;
		if (this.#reconnectAttempts >= this.#maxReconnectAttempts) {
			this.#error = m.errors_networkreconnect();
		}
		const delay = Math.min(BASE_RECONNECT_DELAY_MS * Math.pow(2, this.#reconnectAttempts), MAX_RECONNECT_DELAY_MS);
		this.#reconnectTimeout = setTimeout(() => this.#attemptConnect(), delay);
		this.#reconnectAttempts++;
	}

	disconnect() {
		this.#wantsConnection = false;
		this.#stopHeartbeat();
		if (this.#reconnectTimeout) {
			clearTimeout(this.#reconnectTimeout);
			this.#reconnectTimeout = null;
		}
		if (this.#ws) {
			closeSocket(this.#ws, 'User disconnected');
			this.#ws = null;
		}
		this.#status = 'disconnected';
		this.#reconnectAttempts = 0;
	}

	on<T extends WebSocketEvent['type']>(eventType: T, handler: (event: Extract<WebSocketEvent, { type: T }>) => void) {
		if (!this.#eventHandlers.has(eventType)) {
			this.#eventHandlers.set(eventType, []);
		}
		this.#eventHandlers.get(eventType)!.push(handler as (event: WebSocketEvent) => void);

		return () => {
			const handlers = this.#eventHandlers.get(eventType);
			if (handlers) {
				const index = handlers.indexOf(handler as (event: WebSocketEvent) => void);
				if (index !== -1) {
					handlers.splice(index, 1);
				}
			}
		};
	}

	#startHeartbeat() {
		this.#stopHeartbeat();
		this.#heartbeatInterval = setInterval(() => {
			this.send({ type: 'ping', timestamp: new Date().toISOString() });
		}, WS_HEARTBEAT_INTERVAL_MS);
	}

	#stopHeartbeat() {
		if (this.#heartbeatInterval) {
			clearInterval(this.#heartbeatInterval);
			this.#heartbeatInterval = null;
		}
	}

	send(data: unknown): boolean {
		if (this.#ws && this.#ws.readyState === WebSocket.OPEN) {
			this.#ws.send(JSON.stringify(data));
			return true;
		}
		return false;
	}
}

export const liveWebSocket = new WebSocketStore();
