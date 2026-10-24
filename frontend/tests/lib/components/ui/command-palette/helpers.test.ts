import { describe, it, expect } from 'vitest';
import { resolveLabel, type CommandItem } from '#lib/components/ui/command-palette/helpers.js';

function makeItem(overrides: Partial<CommandItem> = {}): CommandItem {
	return {
		id: 'test-item',
		label: 'Test',
		group: 'navigation',
		keywords: [],
		...overrides
	};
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
});
