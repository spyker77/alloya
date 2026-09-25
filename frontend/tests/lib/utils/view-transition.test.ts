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
	it('absorbs the expected rejection when a navigation supersedes another', async () => {
		const report = vi.spyOn(console, 'error').mockImplementation(() => undefined);
		document.startViewTransition = vi.fn((callback: () => void) => {
			callback();
			return rejectedTransition(new DOMException('superseded', 'InvalidStateError'));
		});

		await transitionNavigation({ complete: Promise.resolve() });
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

		await transitionNavigation({ complete: Promise.resolve() });
		await Promise.resolve();

		expect(report).toHaveBeenCalledOnce();
		expect(report).toHaveBeenCalledWith('View transition failed', error);
	});
});
