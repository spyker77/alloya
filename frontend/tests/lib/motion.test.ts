import { describe, expect, it, vi, beforeEach } from 'vitest';

const reduced = { current: false };
vi.mock('svelte/motion', () => ({ prefersReducedMotion: reduced }));

const { scrollBehavior } = await import('#lib/motion.js');

describe('scrollBehavior', () => {
	beforeEach(() => {
		reduced.current = false;
	});

	it('animates by default', () => {
		expect(scrollBehavior()).toBe('smooth');
	});

	it('jumps instantly when the viewer asked for reduced motion', () => {
		reduced.current = true;
		expect(scrollBehavior()).toBe('auto');
	});

	it('tracks the preference changing at runtime, not just at import', () => {
		expect(scrollBehavior()).toBe('smooth');
		reduced.current = true;
		expect(scrollBehavior()).toBe('auto');
		reduced.current = false;
		expect(scrollBehavior()).toBe('smooth');
	});
});
