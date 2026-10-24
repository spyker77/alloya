import { browser } from '$app/env';
import { closeSocket, openSocket } from '#lib/utils/socket.js';
import { getLiveWebSocketUrl, getToken, tryRefresh } from '#lib/api/client.js';
import * as m from '#lib/i18n/messages-shared.js';
import {
	MAX_RECONNECT_ATTEMPTS,
	BASE_RECONNECT_DELAY_MS,
	MAX_RECONNECT_DELAY_MS,
	WS_HEARTBEAT_INTERVAL_MS,
	WS_CLOSE_AUTH_FAILED
} from '#lib/constants.js';
import type {
	LiveActiveCallsEvent,
	LiveCallEndedEvent,
	LiveCallSnapshotEvent,
	LiveCallStartedEvent,
	LiveCallStatusUpdateEvent,
	LiveDocumentFailedEvent,
	LiveDocumentReadyEvent,
	LivePhoneStatusChangedEvent,
	LivePongEvent,
	LiveTranscriptUpdateEvent,
	LiveWhisperAvailabilityEvent
} from '#lib/api/generated/index.js';

export type WebSocketEvent =
	| LiveCallStartedEvent
	| LiveTranscriptUpdateEvent
	| LiveCallEndedEvent
	| LiveCallStatusUpdateEvent
	| LiveActiveCallsEvent
	| LiveDocumentReadyEvent
	| LiveDocumentFailedEvent
	| LiveWhisperAvailabilityEvent
	| LivePongEvent
	| LiveCallSnapshotEvent
	| LivePhoneStatusChangedEvent
	| { type: 'reconnected'; timestamp: string };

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
	#lastInboundAt = 0;
	#lastPingAt = 0;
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
				this.#lastInboundAt = Date.now();
				this.#lastPingAt = 0;
				this.#startHeartbeat();
			};

			this.#ws.onmessage = (event) => {
				this.#lastInboundAt = Date.now();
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
				this.#forgetSocket();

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

	#forgetSocket() {
		this.#stopHeartbeat();
		this.#status = 'disconnected';
		this.#ws = null;
		this.#sessionEstablished = false;
	}

	#dropStaleSocket() {
		if (!this.#ws) return;
		closeSocket(this.#ws, 'Heartbeat unanswered');
		this.#forgetSocket();
		this.#scheduleReconnect();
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
			if (this.#lastPingAt > this.#lastInboundAt) {
				this.#dropStaleSocket();
				return;
			}
			if (this.send({ type: 'ping', timestamp: new Date().toISOString() })) this.#lastPingAt = Date.now();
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
