import type { Resource, RunOptions } from './resource.svelte';

export function createConsentGate(commit: () => Promise<void>) {
	let open = $state(false);
	let accepted = $state(false);
	let pending = $state(false);
	let note = $state<string | null>(null);
	let settle: ((granted: boolean) => void) | null = null;

	function require(actionNote: string | null): Promise<boolean> {
		finish(false);
		note = actionNote;
		open = true;
		return new Promise<boolean>((resolve) => {
			settle = resolve;
		});
	}

	function finish(granted: boolean) {
		open = false;
		accepted = false;
		pending = false;
		const resolve = settle;
		settle = null;
		resolve?.(granted);
	}

	return {
		get open() {
			return open;
		},
		set open(value: boolean) {
			if (!value && settle) finish(false);
			else open = value;
		},
		get accepted() {
			return accepted;
		},
		set accepted(value: boolean) {
			accepted = value;
		},
		get note() {
			return note;
		},

		require,

		guard<T>(actionNote: string | null, action: Resource<T>): Resource<T> {
			return {
				get data() {
					return action.data;
				},
				get error() {
					return action.error;
				},
				get isLoading() {
					return action.isLoading;
				},
				get isPending() {
					return action.isPending;
				},
				async run(opts?: RunOptions) {
					if (!(await require(actionNote))) return undefined;
					return action.run(opts);
				},
				refresh: () => action.refresh(),
				reset: () => action.reset(),
				setError: (message: string) => action.setError(message)
			};
		},

		async confirm(): Promise<void> {
			if (!accepted || pending || !settle) return;
			const request = settle;
			pending = true;
			try {
				await commit();
				if (request === settle) finish(true);
			} catch (error) {
				if (request !== settle) return;
				pending = false;
				throw error;
			}
		},

		cancel(): void {
			finish(false);
		}
	};
}
