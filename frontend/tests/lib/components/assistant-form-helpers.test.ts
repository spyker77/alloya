import { describe, it, expect } from 'vitest';
import { toggleBuiltinTool, validateToolsJson } from '$lib/components/assistant-form/helpers';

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

describe('validateToolsJson', () => {
	const errors = { mustBeArray: 'Must be an array', invalid: 'Invalid JSON' };

	it('accepts empty/whitespace input', () => {
		expect(validateToolsJson('', errors)).toEqual({ valid: true, error: '' });
		expect(validateToolsJson('   ', errors)).toEqual({ valid: true, error: '' });
	});

	it('accepts valid JSON array', () => {
		expect(validateToolsJson('[{"type":"function"}]', errors)).toEqual({ valid: true, error: '' });
	});

	it('accepts empty array', () => {
		expect(validateToolsJson('[]', errors)).toEqual({ valid: true, error: '' });
	});

	it('rejects non-array JSON', () => {
		expect(validateToolsJson('{"type":"function"}', errors)).toEqual({
			valid: false,
			error: 'Must be an array'
		});
		expect(validateToolsJson('"string"', errors)).toEqual({
			valid: false,
			error: 'Must be an array'
		});
	});

	it('rejects malformed JSON', () => {
		expect(validateToolsJson('{not valid', errors)).toEqual({
			valid: false,
			error: 'Invalid JSON'
		});
		expect(validateToolsJson('[{]', errors)).toEqual({
			valid: false,
			error: 'Invalid JSON'
		});
	});
});
