import { describe, it, expect } from 'vitest';
import { toggleBuiltinTool } from '#lib/components/assistant-form/helpers.js';

describe('toggleBuiltinTool', () => {
	it('adds tool when not present', () => {
		expect(toggleBuiltinTool('end_call', ['transfer_call'])).toEqual(['transfer_call', 'end_call']);
	});

	it('removes tool when already present', () => {
		expect(toggleBuiltinTool('end_call', ['transfer_call', 'end_call'])).toEqual(['transfer_call']);
	});

	it('adds to empty array', () => {
		expect(toggleBuiltinTool('end_call', [])).toEqual(['end_call']);
	});

	it('removes last tool', () => {
		expect(toggleBuiltinTool('end_call', ['end_call'])).toEqual([]);
	});

	it('does not mutate the original array', () => {
		const original = ['a', 'b'];
		toggleBuiltinTool('c', original);
		expect(original).toEqual(['a', 'b']);
	});
});
