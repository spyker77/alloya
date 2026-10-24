import { describe, expect, it, vi } from 'vitest';

import { createResource, RESOURCE_PENDING_MS } from '#lib/utils/resource.svelte.js';
import * as m from '#lib/i18n/messages-shared.js';

describe('createResource', () => {
	it('starts with empty data, no error, not loading', () => {
		const r = createResource(async () => 'x');
		expect(r.data).toBe(null);
		expect(r.error).toBe('');
		expect(r.isLoading).toBe(false);
	});

	it('toggles isLoading around the fetch and stores the result on success', async () => {
		let resolve!: (v: number) => void;
		const r = createResource(() => new Promise<number>((res) => (resolve = res)));

		const promise = r.run();
		expect(r.isLoading).toBe(true);

		resolve(42);
		const result = await promise;

		expect(result).toBe(42);
		expect(r.data).toBe(42);
		expect(r.error).toBe('');
		expect(r.isLoading).toBe(false);
	});

	it('captures errors via the default mapper and returns undefined', async () => {
		const r = createResource(async () => {
			throw new Error('boom');
		});

		const result = await r.run();

		expect(result).toBeUndefined();
		expect(r.data).toBe(null);
		expect(r.error).toBe('boom');
		expect(r.isLoading).toBe(false);
	});

	it('uses a custom onError mapper when provided', async () => {
		const onError = vi.fn(() => 'mapped');
		const r = createResource(
			async () => {
				throw new Error('raw');
			},
			{ onError }
		);

		await r.run();

		expect(onError).toHaveBeenCalledOnce();
		expect(r.error).toBe('mapped');
	});

	it('clears prior error on a new run', async () => {
		let shouldThrow = true;
		const r = createResource(async () => {
			if (shouldThrow) throw new Error('first');
			return 'ok';
		});

		await r.run();
		expect(r.error).toBe('first');

		shouldThrow = false;
		await r.run();
		expect(r.error).toBe('');
		expect(r.data).toBe('ok');
	});

	it('silent run skips loading + error toggles but still updates data', async () => {
		const r = createResource(async () => 'value');
		r.setError('stale');

		const promise = r.run({ silent: true });
		expect(r.isLoading).toBe(false);
		expect(r.error).toBe('stale');

		await promise;
		expect(r.data).toBe('value');
		expect(r.error).toBe('stale'); // preserved on silent
	});

	it('silent run swallows errors without overwriting prior error state', async () => {
		const r = createResource(async () => {
			throw new Error('background-failure');
		});

		await r.run({ silent: true });

		expect(r.error).toBe(''); // never set, since silent
		expect(r.isLoading).toBe(false);
	});

	describe('isPending', () => {
		it('stays false for a fetch that beats the delay, so a fast switch never dims the content', async () => {
			vi.useFakeTimers();
			try {
				let resolve!: (v: string) => void;
				const r = createResource(() => new Promise<string>((res) => (resolve = res)));

				const p = r.run();
				expect(r.isLoading).toBe(true);

				await vi.advanceTimersByTimeAsync(RESOURCE_PENDING_MS - 100);
				resolve('fresh');
				await p;

				expect(r.isPending).toBe(false);
			} finally {
				vi.useRealTimers();
			}
		});

		it('turns true once the fetch outlasts the delay, so a slow one still reports itself', async () => {
			vi.useFakeTimers();
			try {
				const r = createResource(() => new Promise<string>(() => {}), { timeoutMs: null });
				void r.run();

				await vi.advanceTimersByTimeAsync(RESOURCE_PENDING_MS);

				expect(r.isPending).toBe(true);
				expect(r.isLoading).toBe(true);
			} finally {
				vi.useRealTimers();
			}
		});

		it('clears on settle and on reset, so a dim can never outlive its own fetch', async () => {
			vi.useFakeTimers();
			try {
				let resolve!: (v: string) => void;
				const r = createResource(() => new Promise<string>((res) => (resolve = res)));
				const p = r.run();
				await vi.advanceTimersByTimeAsync(RESOURCE_PENDING_MS);
				expect(r.isPending).toBe(true);

				resolve('done');
				await p;
				expect(r.isPending).toBe(false);

				void r.run();
				await vi.advanceTimersByTimeAsync(RESOURCE_PENDING_MS);
				r.reset();
				expect(r.isPending).toBe(false);
			} finally {
				vi.useRealTimers();
			}
		});

		it('never arms on a silent poll — nobody asked, so nothing may dim', async () => {
			vi.useFakeTimers();
			try {
				const r = createResource(() => new Promise<string>(() => {}), { timeoutMs: null });
				void r.run({ silent: true });

				await vi.advanceTimersByTimeAsync(RESOURCE_PENDING_MS * 2);

				expect(r.isPending).toBe(false);
			} finally {
				vi.useRealTimers();
			}
		});
	});

	it('immediate option fires fetcher at construction time', async () => {
		const fetcher = vi.fn(async () => 'init');
		createResource(fetcher, { immediate: true });

		await Promise.resolve();
		await Promise.resolve();
		expect(fetcher).toHaveBeenCalledOnce();
	});

	it('refresh re-runs the fetcher', async () => {
		const fetcher = vi.fn(async () => 'v');
		const r = createResource(fetcher);

		await r.refresh();
		await r.refresh();
		expect(fetcher).toHaveBeenCalledTimes(2);
	});

	it('reset clears data, error and loading flag', async () => {
		const r = createResource(async () => 'x');
		await r.run();
		r.setError('err');

		r.reset();
		expect(r.data).toBe(null);
		expect(r.error).toBe('');
		expect(r.isLoading).toBe(false);
	});

	it('setError sets the error without touching data', async () => {
		const r = createResource(async () => 'x');
		await r.run();

		r.setError('manual');
		expect(r.error).toBe('manual');
		expect(r.data).toBe('x');
	});

	describe('concurrency', () => {
		function deferred<T>() {
			const resolvers: Array<(v: T) => void> = [];
			const fetcher = () => new Promise<T>((res) => resolvers.push(res));
			return { fetcher, resolvers };
		}

		it('drops a stale out-of-order response — the latest run wins', async () => {
			const { fetcher, resolvers } = deferred<string>();
			const r = createResource(fetcher);

			const pA = r.run();
			const pB = r.run();

			resolvers[1]('B'); // newer settles first
			await pB;
			expect(r.data).toBe('B');

			resolvers[0]('A'); // older settles later — must not overwrite
			await pA;
			expect(r.data).toBe('B');
		});

		it('keeps isLoading until the latest run settles', async () => {
			const { fetcher, resolvers } = deferred<string>();
			const r = createResource(fetcher);

			const pA = r.run();
			const pB = r.run();
			expect(r.isLoading).toBe(true);

			resolvers[0]('A'); // superseded run settles
			await pA;
			expect(r.isLoading).toBe(true); // latest still in flight

			resolvers[1]('B');
			await pB;
			expect(r.isLoading).toBe(false);
		});

		it('a silent poll superseding a non-silent run does not strand the spinner', async () => {
			const { fetcher, resolvers } = deferred<string>();
			const r = createResource(fetcher);

			const pA = r.run();
			const pB = r.run({ silent: true });
			expect(r.isLoading).toBe(true);

			resolvers[1]('poll'); // silent + newer commits data
			await pB;
			expect(r.data).toBe('poll');

			resolvers[0]('A'); // non-silent + older settles — clears spinner, keeps newer data
			await pA;
			expect(r.isLoading).toBe(false);
			expect(r.data).toBe('poll');
		});

		it('reset() discards an in-flight run result', async () => {
			const { fetcher, resolvers } = deferred<string>();
			const r = createResource(fetcher);

			const p = r.run();
			r.reset();
			resolvers[0]('late');
			await p;

			expect(r.data).toBe(null);
			expect(r.isLoading).toBe(false);
		});
	});
	describe('deadline', () => {
		it('recovers a hung fetcher: isLoading clears and the Russian message surfaces', async () => {
			vi.useFakeTimers();
			try {
				const r = createResource(() => new Promise<string>(() => {}), { timeoutMs: 1000 });
				const p = r.run();
				expect(r.isLoading).toBe(true);

				await vi.advanceTimersByTimeAsync(1000);
				await p;

				expect(r.isLoading).toBe(false);
				expect(r.error).toBe(m.errors_servernotresponding());
			} finally {
				vi.useRealTimers();
			}
		});

		it('aborts the signal it hands the fetcher so a wired caller really cancels', async () => {
			vi.useFakeTimers();
			try {
				let seen: AbortSignal | undefined;
				const r = createResource(
					(signal) => {
						seen = signal;
						return new Promise<string>(() => {});
					},
					{ timeoutMs: 1000 }
				);
				const p = r.run();
				expect(seen?.aborted).toBe(false);

				await vi.advanceTimersByTimeAsync(1000);
				await p;

				expect(seen?.aborted).toBe(true);
			} finally {
				vi.useRealTimers();
			}
		});

		it('timeoutMs null leaves a long transfer alone', async () => {
			vi.useFakeTimers();
			try {
				let resolve!: (v: string) => void;
				const r = createResource(() => new Promise<string>((res) => (resolve = res)), { timeoutMs: null });
				const p = r.run();

				await vi.advanceTimersByTimeAsync(10 * 60_000);
				expect(r.isLoading).toBe(true);
				expect(r.error).toBe('');

				resolve('done');
				await p;
				expect(r.data).toBe('done');
			} finally {
				vi.useRealTimers();
			}
		});

		it('a fetcher that finishes in time is untouched and clears its timer', async () => {
			vi.useFakeTimers();
			try {
				const r = createResource(async () => 'quick', { timeoutMs: 1000 });
				await r.run();
				expect(r.data).toBe('quick');
				expect(r.error).toBe('');
				await vi.advanceTimersByTimeAsync(5000);
				expect(r.error).toBe('');
			} finally {
				vi.useRealTimers();
			}
		});
	});
});
