/**
 * WebSocket message shapes that aren't part of the OpenAPI spec.
 *
 * The OpenAPI schema only covers REST endpoints — WebSocket events flow
 * through ``/api/playground/*`` and ``/api/live/*`` channels that the
 * hey-api generator can't describe. These hand-written types stay in
 * lockstep with the backend's ``LiveMessageTypeEnum`` and the playground
 * session message shapes.
 */

/**
 * Message received on the playground WebSocket (web-call / chat modes).
 *
 * Fields are optional because different ``type`` values carry different
 * payloads — callers narrow on ``type`` before reading the rest.
 */
export interface PlaygroundMessage {
	type: string;
	speaker?: 'user' | 'assistant';
	role?: 'user' | 'assistant';
	text?: string;
	content?: string;
	audio?: string;
	message?: string;
	name?: string;
	reason?: string;
	session_id?: string;
	speaking?: boolean;
	done?: boolean;
}
