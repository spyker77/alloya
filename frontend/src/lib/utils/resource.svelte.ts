/**
 * Small Svelte 5 composable that wraps ``data / error / isLoading`` +
 * ``try/catch/finally`` into a reusable resource. Works for both
 * mount-triggered loads (``immediate: true``) and user-triggered actions.
 * ``error`` is a pre-formatted display string (not ``unknown``).
 */

import { getErrorMessage } from '$lib/utils';
import * as m from '$lib/i18n/messages';

export interface ResourceOptions {
	immediate?: boolean;
	/** Override the error-to-display-string transform. */
	onError?: (err: unknown) => string;
}

export interface Resource<T> {
	readonly data: T | null;
	readonly error: string;
	readonly isLoading: boolean;
	run(): Promise<T | undefined>;
	reset(): void;
	/** Set a display error without running the fetcher — for client validation. */
	setError(message: string): void;
}

export function createResource<T>(fetcher: () => Promise<T>, options: ResourceOptions = {}): Resource<T> {
	const onError = options.onError ?? ((err: unknown) => getErrorMessage(err, m.errors_generic()));

	let data = $state<T | null>(null);
	let error = $state('');
	let isLoading = $state(false);

	async function run(): Promise<T | undefined> {
		error = '';
		isLoading = true;
		try {
			const result = await fetcher();
			data = result;
			return result;
		} catch (err) {
			error = onError(err);
			return undefined;
		} finally {
			isLoading = false;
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
		reset,
		setError
	};
}
