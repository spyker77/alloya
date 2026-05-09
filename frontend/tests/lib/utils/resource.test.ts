import { describe, expect, it, vi } from 'vitest';

import { createResource } from '$lib/utils/resource.svelte';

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
});
