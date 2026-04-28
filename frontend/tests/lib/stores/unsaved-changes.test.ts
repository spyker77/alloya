import { beforeEach, describe, expect, it } from 'vitest';

import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';

beforeEach(() => {
	unsavedChanges.clearAll();
});

describe('unsavedChanges', () => {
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
