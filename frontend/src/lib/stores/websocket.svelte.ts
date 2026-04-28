import { browser } from '$app/environment';
import { getToken, tryRefresh } from '$lib/api/client';
import * as m from '$lib/i18n/messages';
import {
	APP_SUBPROTOCOL,
	TOKEN_SUBPROTOCOL_PREFIX,
	MAX_RECONNECT_ATTEMPTS,
	BASE_RECONNECT_DELAY_MS,
	MAX_RECONNECT_DELAY_MS,
	WS_HEARTBEAT_INTERVAL_MS
} from '$lib/constants';
import type { SpeakerType } from '$lib/constants';

/**
 * All WebSocket event types for the workspace live channel.
 *
 * Backend publishes events via:
 * - publish_workspace_event(workspace_id, event) — the ONLY publish API
 *
 * Frontend subscribes via:
 * - liveWebSocket.on('event_type', handler)
 *
 * To add a new event:
 * 1. Add the type to this union
 * 2. Publish from backend: await publish_workspace_event(ws_id, {"type": "...", ...})
 * 3. Subscribe in the relevant page/component
 *
 * NOTE: `active_calls`, `ping`, and `pong` are frontend-only transport types
 * not defined in backend `LiveMessageTypeEnum`. The frontend type is the
 * intentional superset — backend enum only covers DB-persisted event types.
 */
export type WebSocketEvent =
	| {
			type: 'call_started';
			call_id: string;
			data: {
				called_number: string;
				direction: string;
				status?: string;
				assistant_id?: string;
				started_at?: string;
				messages?: Array<{ speaker: SpeakerType; time: string; message: string }>;
			};
			timestamp: string;
	  }
	| {
			type: 'transcript_update';
			call_id: string;
			message: { speaker: SpeakerType; time: string; message: string; audio_offset_ms?: number | null };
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
			type: 'whisper_sent';
			call_id: string;
			text: string;
			timestamp: string;
	  }
	| {
			type: 'ping' | 'pong';
			timestamp: string;
	  }
	| {
			/** Synthetic event dispatched after a WebSocket reconnection.
			 *  Pages should re-fetch stale data when they receive this. */
			type: 'reconnected';
			timestamp: string;
	  }
	| {
			/** Server response to a subscribe_call request with the full call state. */
			type: 'call_snapshot';
			call_id: string;
			call: import('$lib/api/generated').CallResponse | null;
			found: boolean;
			timestamp: string;
	  }
	| {
			type: 'website_crawl_started';
			website_source_id: string;
			timestamp: string;
	  }
	| {
			type: 'website_crawl_progress';
			website_source_id: string;
			pages_crawled: number;
			max_pages: number;
			timestamp: string;
	  }
	| {
			type: 'website_crawl_complete';
			website_source_id: string;
			page_count: number;
			timestamp: string;
	  }
	| {
			type: 'website_crawl_failed';
			website_source_id: string;
			error: string;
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

	#ws: WebSocket | null = null;
	#reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
	#heartbeatInterval: ReturnType<typeof setInterval> | null = null;
	#maxReconnectAttempts = MAX_RECONNECT_ATTEMPTS;
	#eventHandlers = new Map<string, Array<(event: WebSocketEvent) => void>>();
	#hasConnectedBefore = false;

	get status() {
		return this.#status;
	}

	get error() {
		return this.#error;
	}

	get isConnected() {
		return this.#status === 'connected';
	}

	#getWebSocketUrl(): string {
		const apiUrl = import.meta.env.VITE_API_URL;

		let baseUrl: string;
		if (apiUrl === '') {
			baseUrl = window.location.origin;
		} else if (apiUrl) {
			baseUrl = apiUrl;
		} else {
			baseUrl = 'http://localhost:8000';
		}

		const wsUrl = baseUrl.replace(/^http/, 'ws');
		return `${wsUrl}/api/live/ws`;
	}

	connect() {
		// Reset retry budget — every explicit connect() starts a fresh cycle.
		// (Automatic retries go through #attemptConnect via #scheduleReconnect
		//  and keep their own counter.)
		this.#reconnectAttempts = 0;
		this.#attemptConnect();
	}

	#attemptConnect() {
		if (!browser) return;
		if (this.#ws || this.#status === 'connecting') return;

		const token = getToken();
		if (!token) {
			this.#status = 'error';
			this.#error = 'Not authenticated';
			return;
		}

		this.#status = 'connecting';
		this.#error = null;

		try {
			// Pass token via Sec-WebSocket-Protocol header (not URL) to avoid leaking in logs
			this.#ws = new WebSocket(this.#getWebSocketUrl(), [`${TOKEN_SUBPROTOCOL_PREFIX}${token}`, APP_SUBPROTOCOL]);

			this.#ws.onopen = () => {
				const isReconnect = this.#hasConnectedBefore;
				this.#status = 'connected';
				this.#reconnectAttempts = 0;
				this.#error = null;
				this.#hasConnectedBefore = true;
				this.#startHeartbeat();

				// After a reconnect, notify subscribers so pages can re-fetch stale data.
				if (isReconnect) {
					const handlers = this.#eventHandlers.get('reconnected') || [];
					const event: WebSocketEvent = { type: 'reconnected', timestamp: new Date().toISOString() };
					// Stagger reconnect handlers to avoid thundering herd on the backend.
					handlers.forEach((handler, i) => {
						setTimeout(() => handler(event), i * 100);
					});
				}
			};

			this.#ws.onmessage = (event) => {
				try {
					const data: WebSocketEvent = JSON.parse(event.data);

					// Dispatch to registered handlers
					const handlers = this.#eventHandlers.get(data.type) || [];
					handlers.forEach((handler) => handler(data));
				} catch (e) {
					console.error('[WebSocket] Failed to parse message:', e);
				}
			};

			this.#ws.onerror = () => {
				this.#status = 'error';
				this.#error = 'Connection error';
			};

			this.#ws.onclose = (event) => {
				this.#stopHeartbeat();
				this.#status = 'disconnected';
				this.#ws = null;

				// Token expired/invalid — try refreshing before reconnect.
				// Code 4001 is sent by the backend handler when auth fails.
				// Code 1006 (abnormal closure) occurs when a proxy/server rejects the
				// HTTP upgrade (e.g., 403 for expired token) before the WebSocket is
				// established. On first failure, attempt token refresh before falling
				// back to exponential backoff.
				if (event.code === 4001 || (event.code === 1006 && this.#reconnectAttempts === 0)) {
					tryRefresh()
						.then((refreshed: boolean) => {
							if (refreshed) {
								this.#reconnectAttempts = 0;
								this.#attemptConnect();
							} else if (event.code === 4001) {
								this.#status = 'error';
								this.#error = 'Authentication expired';
							} else {
								// Refresh didn't help — fall through to backoff
								this.#scheduleReconnect();
							}
						})
						.catch(() => {
							this.#status = 'error';
							this.#error = 'Authentication expired';
						});
					return;
				}

				// Auto-reconnect if not a normal close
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

	#scheduleReconnect() {
		if (this.#reconnectAttempts < this.#maxReconnectAttempts) {
			const delay = Math.min(BASE_RECONNECT_DELAY_MS * Math.pow(2, this.#reconnectAttempts), MAX_RECONNECT_DELAY_MS);
			this.#reconnectTimeout = setTimeout(() => this.#attemptConnect(), delay);
			this.#reconnectAttempts++;
		} else {
			this.#error = m.errors_networkreconnect();
		}
	}

	disconnect() {
		this.#stopHeartbeat();
		if (this.#reconnectTimeout) {
			clearTimeout(this.#reconnectTimeout);
			this.#reconnectTimeout = null;
		}
		if (this.#ws) {
			// Detach handlers before closing to prevent ghost callbacks.
			this.#ws.onopen = null;
			this.#ws.onmessage = null;
			this.#ws.onerror = null;
			this.#ws.onclose = null;
			this.#ws.close(1000, 'User disconnected');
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

		// Return unsubscribe function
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
