export const RETRYABLE_STATUS = new Set([502, 503, 504]);
export const IDEMPOTENT_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);
export const DEFAULT_MAX_RETRIES = 3;
export const DEFAULT_RETRY_BASE_MS = 300;

export const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export function backoffMs(attempt: number, baseMs: number): number {
	return Math.random() * baseMs * 2 ** attempt;
}
