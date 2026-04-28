import { describe, it, expect } from 'vitest';
import {
	resolveLabel,
	isToggleShortcut,
	isCloseShortcut,
	type CommandItem
} from '$lib/components/ui/command-palette/helpers';

function makeItem(overrides: Partial<CommandItem> = {}): CommandItem {
	return {
		id: 'test-item',
		label: 'Test',
		group: 'navigation',
		keywords: [],
		...overrides
	};
}

function makeKeyboardEvent(key: string, opts: Partial<{ metaKey: boolean; ctrlKey: boolean }> = {}): KeyboardEvent {
	return new KeyboardEvent('keydown', { key, ...opts });
}

describe('command palette helpers', () => {
	describe('resolveLabel', () => {
		it('returns string label as-is', () => {
			const item = makeItem({ label: 'Dashboard' });
			expect(resolveLabel(item)).toBe('Dashboard');
		});

		it('calls function label and returns result', () => {
			const item = makeItem({ label: () => 'Dynamic Label' });
			expect(resolveLabel(item)).toBe('Dynamic Label');
		});

		it('handles empty string label', () => {
			const item = makeItem({ label: '' });
			expect(resolveLabel(item)).toBe('');
		});

		it('handles function returning empty string', () => {
			const item = makeItem({ label: () => '' });
			expect(resolveLabel(item)).toBe('');
		});
	});

	describe('isToggleShortcut', () => {
		it('returns true for Cmd+K (macOS)', () => {
			expect(isToggleShortcut(makeKeyboardEvent('k', { metaKey: true }))).toBe(true);
		});

		it('returns true for Ctrl+K (Windows/Linux)', () => {
			expect(isToggleShortcut(makeKeyboardEvent('k', { ctrlKey: true }))).toBe(true);
		});

		it('returns false for plain K', () => {
			expect(isToggleShortcut(makeKeyboardEvent('k'))).toBe(false);
		});

		it('returns false for Cmd+other key', () => {
			expect(isToggleShortcut(makeKeyboardEvent('j', { metaKey: true }))).toBe(false);
		});

		it('returns false for Escape', () => {
			expect(isToggleShortcut(makeKeyboardEvent('Escape'))).toBe(false);
		});
	});

	describe('isCloseShortcut', () => {
		it('returns true for Escape when open', () => {
			expect(isCloseShortcut(makeKeyboardEvent('Escape'), true)).toBe(true);
		});

		it('returns false for Escape when closed', () => {
			expect(isCloseShortcut(makeKeyboardEvent('Escape'), false)).toBe(false);
		});

		it('returns false for other keys when open', () => {
			expect(isCloseShortcut(makeKeyboardEvent('Enter'), true)).toBe(false);
		});
	});
});
