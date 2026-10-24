import { afterEach, describe, expect, it, vi } from 'vitest';

import { transitionNavigation } from '../../../src/lib/utils/view-transition';

const original = document.startViewTransition;

afterEach(() => {
	document.startViewTransition = original;
	vi.restoreAllMocks();
});

function rejectedTransition(error: Error): ViewTransition {
	const rejected = Promise.reject(error);
	return {
		ready: rejected,
		updateCallbackDone: rejected,
		finished: rejected,
		types: new Set<string>() as ViewTransitionTypeSet,
		skipTransition: vi.fn()
	};
}

describe('view-transition navigation coordinator', () => {
	it('skips shallow goto updates but waits for a history navigation to complete', async () => {
		let finish!: () => void;
		const complete = new Promise<void>((resolve) => (finish = resolve));
		const completed = vi.fn();
		let callbackDone!: Promise<void>;
		document.startViewTransition = vi.fn((callback: () => void | Promise<void>) => {
			callbackDone = Promise.resolve(callback()).then(completed);
			return {
				ready: Promise.resolve(),
				updateCallbackDone: callbackDone,
				finished: callbackDone,
				types: new Set<string>() as ViewTransitionTypeSet,
				skipTransition: vi.fn()
			};
		});

		expect(transitionNavigation({ complete, shallow: true, type: 'goto' })).toBeUndefined();
		expect(document.startViewTransition).not.toHaveBeenCalled();
		await transitionNavigation({ complete, shallow: true, type: 'popstate' });
		expect(document.startViewTransition).toHaveBeenCalledOnce();
		expect(completed).not.toHaveBeenCalled();
		finish();
		await callbackDone;
		expect(completed).toHaveBeenCalledOnce();
	});

	it('absorbs the expected rejection when a navigation supersedes another', async () => {
		const report = vi.spyOn(console, 'error').mockImplementation(() => undefined);
		document.startViewTransition = vi.fn((callback: () => void) => {
			callback();
			return rejectedTransition(new DOMException('superseded', 'InvalidStateError'));
		});

		await transitionNavigation({ complete: Promise.resolve(), shallow: false, type: 'goto' });
		await Promise.resolve();

		expect(report).not.toHaveBeenCalled();
	});

	it('reports an unexpected callback failure exactly once', async () => {
		const report = vi.spyOn(console, 'error').mockImplementation(() => undefined);
		const error = new Error('render failed');
		document.startViewTransition = vi.fn((callback: () => void) => {
			callback();
			return rejectedTransition(error);
		});

		await transitionNavigation({ complete: Promise.resolve(), shallow: false, type: 'goto' });
		await Promise.resolve();

		expect(report).toHaveBeenCalledOnce();
		expect(report).toHaveBeenCalledWith('View transition failed', error);
	});

	it('skips the transition when the router aborts its navigation without reporting a rendering error', async () => {
		const report = vi.spyOn(console, 'error').mockImplementation(() => undefined);
		const skipTransition = vi.fn();
		let abort!: (error: Error) => void;
		const complete = new Promise<void>((_resolve, reject) => (abort = reject));
		let callbackDone!: Promise<void>;
		document.startViewTransition = vi.fn((callback: () => void | Promise<void>) => {
			callbackDone = Promise.resolve(callback());
			return {
				ready: Promise.resolve(),
				updateCallbackDone: callbackDone,
				finished: callbackDone,
				types: new Set<string>() as ViewTransitionTypeSet,
				skipTransition
			};
		});

		await transitionNavigation({ complete, shallow: false, type: 'goto' });
		abort(new Error('navigation aborted'));
		await callbackDone.catch(() => undefined);
		expect(skipTransition).toHaveBeenCalledOnce();
		expect(report).not.toHaveBeenCalled();
	});
});
