import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

beforeAll(async () => {
	await import('#lib/stores/unsaved-changes.svelte.js');
});

describe('unsavedChanges', () => {
	let unsavedChanges: Awaited<typeof import('#lib/stores/unsaved-changes.svelte.js')>['unsavedChanges'];

	beforeEach(async () => {
		vi.resetModules();
		const module = await import('#lib/stores/unsaved-changes.svelte.js');
		unsavedChanges = module.unsavedChanges;
	});

	it('reports no dirty flags when empty', () => {
		expect(unsavedChanges.hasAny).toBe(false);
	});

	it('flips hasAny when any id is set dirty', () => {
		unsavedChanges.set('assistant-form', true);
		expect(unsavedChanges.hasAny).toBe(true);
	});

	it('treats set(id, false) as a deletion', () => {
		unsavedChanges.set('assistant-form', true);
		unsavedChanges.set('assistant-form', false);
		expect(unsavedChanges.hasAny).toBe(false);
	});

	it('tracks ids independently', () => {
		unsavedChanges.set('assistant-form', true);
		unsavedChanges.set('billing-form', true);
		unsavedChanges.set('assistant-form', false);
		expect(unsavedChanges.hasAny).toBe(true);

		unsavedChanges.set('billing-form', false);
		expect(unsavedChanges.hasAny).toBe(false);
	});

	it('clearAll resets every flag at once', () => {
		unsavedChanges.set('a', true);
		unsavedChanges.set('b', true);
		unsavedChanges.set('c', true);

		unsavedChanges.clearAll();

		expect(unsavedChanges.hasAny).toBe(false);
	});

	it('repeated set(id, true) stays dirty without leaking duplicates', () => {
		unsavedChanges.set('assistant-form', true);
		unsavedChanges.set('assistant-form', true);
		expect(unsavedChanges.hasAny).toBe(true);

		unsavedChanges.set('assistant-form', false);
		expect(unsavedChanges.hasAny).toBe(false);
	});
});
