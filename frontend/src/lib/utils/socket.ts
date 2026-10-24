import { APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX } from '#lib/constants.js';

export function openSocket(url: string, token: string | null): WebSocket {
	return new WebSocket(url, token ? [`${TOKEN_SUBPROTOCOL_PREFIX}${token}`, APP_SUBPROTOCOL] : []);
}

export function closeSocket(socket: WebSocket, reason: string): void {
	socket.onopen = null;
	socket.onmessage = null;
	socket.onerror = null;
	socket.onclose = null;
	socket.close(1000, reason);
}
