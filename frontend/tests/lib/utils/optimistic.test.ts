import { describe, expect, it } from 'vitest';

import { optimisticRemove, optimisticPatchItem } from '#lib/utils/optimistic.js';

function listOf<T>(initial: T[]) {
	let arr = [...initial];
	return { read: () => arr, write: (next: T[]) => (arr = next), get: () => arr };
}

const ids = (xs: { id: string }[]) => xs.map((x) => x.id).sort();

describe('optimisticRemove', () => {
	it('removes immediately on success', async () => {
		const c = listOf([{ id: 'a' }, { id: 'b' }]);
		await optimisticRemove(
			c.read,
			c.write,
			(x) => x.id === 'a',
			async () => {}
		);
		expect(ids(c.get())).toEqual(['b']);
	});

	it('rolls back (re-inserts) on error', async () => {
		const c = listOf([{ id: 'a' }, { id: 'b' }]);
		await expect(
			optimisticRemove(
				c.read,
				c.write,
				(x) => x.id === 'a',
				async () => {
					throw new Error('boom');
				}
			)
		).rejects.toThrow('boom');
		expect(ids(c.get())).toEqual(['a', 'b']);
	});

	it('does not clobber a concurrent delete when one fails', async () => {
		const c = listOf([{ id: 'a' }, { id: 'b' }, { id: 'c' }]);
		const failA = optimisticRemove(
			c.read,
			c.write,
			(x) => x.id === 'a',
			async () => {
				await Promise.resolve();
				throw new Error('a failed');
			}
		);
		const okB = optimisticRemove(
			c.read,
			c.write,
			(x) => x.id === 'b',
			async () => {}
		);
		await Promise.allSettled([failA, okB]);
		expect(ids(c.get())).toEqual(['a', 'c']); // 'a' restored, 'b' stays gone, 'c' untouched
	});
});

describe('optimisticPatchItem', () => {
	it('patches immediately on success', async () => {
		const c = listOf([
			{ id: 'a', role: 'member' },
			{ id: 'b', role: 'member' }
		]);
		await optimisticPatchItem(
			c.read,
			c.write,
			(x) => x.id === 'a',
			{ role: 'admin' },
			async () => {}
		);
		expect(c.get().find((x) => x.id === 'a')?.role).toBe('admin');
	});

	it('rolls back only the patched item on error', async () => {
		const c = listOf([{ id: 'a', role: 'member' }]);
		await expect(
			optimisticPatchItem(
				c.read,
				c.write,
				(x) => x.id === 'a',
				{ role: 'admin' },
				async () => {
					throw new Error('boom');
				}
			)
		).rejects.toThrow('boom');
		expect(c.get().find((x) => x.id === 'a')?.role).toBe('member');
	});

	it('does not clobber a concurrent patch when one fails', async () => {
		const c = listOf([
			{ id: 'a', role: 'member' },
			{ id: 'b', role: 'member' }
		]);
		const failA = optimisticPatchItem(
			c.read,
			c.write,
			(x) => x.id === 'a',
			{ role: 'admin' },
			async () => {
				await Promise.resolve();
				throw new Error('a failed');
			}
		);
		const okB = optimisticPatchItem(
			c.read,
			c.write,
			(x) => x.id === 'b',
			{ role: 'viewer' },
			async () => {}
		);
		await Promise.allSettled([failA, okB]);
		expect(c.get().find((x) => x.id === 'a')?.role).toBe('member'); // rolled back
		expect(c.get().find((x) => x.id === 'b')?.role).toBe('viewer'); // survived
	});
});
