import { toast } from 'svelte-sonner';
import { getErrorMessage } from '#lib/utils/index.js';
import * as m from '#lib/i18n/messages-shared.js';

export const RESOURCE_TIMEOUT_MS = 60_000;
export const RESOURCE_PENDING_MS = 400;

export class ResourceTimeoutError extends Error {
	constructor() {
		super(m.errors_servernotresponding());
		this.name = 'ResourceTimeoutError';
	}
}

export interface ResourceOptions {
	immediate?: boolean;
	onError?: (err: unknown) => string;
	timeoutMs?: number | null;
	toast?: boolean;
}

export interface RunOptions {
	silent?: boolean;
}

export interface Resource<T> {
	readonly data: T | null;
	readonly error: string;
	readonly isLoading: boolean;
	readonly isPending: boolean;
	run(opts?: RunOptions): Promise<T | undefined>;
	refresh(): Promise<void>;
	reset(): void;
	setError(message: string): void;
}

export function createResource<T>(
	fetcher: (signal: AbortSignal) => Promise<T>,
	options: ResourceOptions = {}
): Resource<T> {
	const onError = options.onError ?? ((err: unknown) => getErrorMessage(err, m.errors_generic()));
	const timeoutMs = options.timeoutMs === undefined ? RESOURCE_TIMEOUT_MS : options.timeoutMs;

	let data = $state<T | null>(null);
	let error = $state('');
	let isLoading = $state(false);
	let isPending = $state(false);
	let pendingTimer: ReturnType<typeof setTimeout> | null = null;
	let runToken = 0;
	let loadToken = 0;
	let inFlight: AbortController | null = null;

	function settlePending() {
		if (pendingTimer !== null) {
			clearTimeout(pendingTimer);
			pendingTimer = null;
		}
		isPending = false;
	}

	async function run(opts?: RunOptions): Promise<T | undefined> {
		const silent = opts?.silent === true;
		const rt = ++runToken;
		let lt = loadToken;
		if (!silent) {
			lt = ++loadToken;
			error = '';
			isLoading = true;
			if (!isPending && pendingTimer === null) {
				pendingTimer = setTimeout(() => {
					pendingTimer = null;
					isPending = isLoading;
				}, RESOURCE_PENDING_MS);
			}
		}
		const controller = new AbortController();
		inFlight?.abort();
		inFlight = controller;
		let deadline: ReturnType<typeof setTimeout> | null = null;
		try {
			const result = await (timeoutMs === null
				? fetcher(controller.signal)
				: Promise.race([
						fetcher(controller.signal),
						new Promise<never>((_, reject) => {
							deadline = setTimeout(() => {
								controller.abort();
								reject(new ResourceTimeoutError());
							}, timeoutMs);
						})
					]));
			if (rt === runToken) data = result;
			return result;
		} catch (err) {
			if (rt === runToken && !silent && lt === loadToken) {
				error = onError(err);
				if (options.toast) toast.error(error);
			}
			return undefined;
		} finally {
			if (deadline !== null) clearTimeout(deadline);
			if (inFlight === controller) inFlight = null;
			if (!silent && lt === loadToken) {
				isLoading = false;
				settlePending();
			}
		}
	}

	function reset() {
		runToken++;
		loadToken++;
		inFlight?.abort();
		inFlight = null;
		data = null;
		error = '';
		isLoading = false;
		settlePending();
	}

	function setError(message: string) {
		error = message;
	}

	if (options.immediate) {
		void run();
	}

	async function refresh(): Promise<void> {
		await run();
	}

	return {
		get data() {
			return data;
		},
		get error() {
			return error;
		},
		get isLoading() {
			return isLoading;
		},
		get isPending() {
			return isPending;
		},
		run,
		refresh,
		reset,
		setError
	};
}
