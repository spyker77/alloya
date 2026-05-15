import { getErrorMessage } from '$lib/utils';
import * as m from '$lib/i18n/messages-shared';

export interface ResourceOptions {
	immediate?: boolean;
	onError?: (err: unknown) => string;
}

export interface RunOptions {
	// Skip isLoading + error toggle. For background polling/reconnect refresh
	// where a spinner flicker would hurt UX.
	silent?: boolean;
}

export interface Resource<T> {
	readonly data: T | null;
	readonly error: string;
	readonly isLoading: boolean;
	run(opts?: RunOptions): Promise<T | undefined>;
	refresh(): Promise<void>;
	reset(): void;
	setError(message: string): void;
}

export function createResource<T>(fetcher: () => Promise<T>, options: ResourceOptions = {}): Resource<T> {
	const onError = options.onError ?? ((err: unknown) => getErrorMessage(err, m.errors_generic()));

	let data = $state<T | null>(null);
	let error = $state('');
	let isLoading = $state(false);

	async function run(opts?: RunOptions): Promise<T | undefined> {
		const silent = opts?.silent === true;
		if (!silent) {
			error = '';
			isLoading = true;
		}
		try {
			const result = await fetcher();
			data = result;
			return result;
		} catch (err) {
			if (!silent) error = onError(err);
			return undefined;
		} finally {
			if (!silent) isLoading = false;
		}
	}

	function reset() {
		data = null;
		error = '';
		isLoading = false;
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
		run,
		refresh,
		reset,
		setError
	};
}
