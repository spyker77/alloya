import { describe, it, expect } from 'vitest';
import { extractErrorMessage } from '#lib/api/client.js';

describe('extractErrorMessage', () => {
	describe('custom backend format', () => {
		it('extracts message from nested error object', () => {
			const error = {
				error: {
					code: 'validation_error',
					message: 'Email already registered',
					request_id: 'abc123'
				}
			};
			expect(extractErrorMessage(error, 400)).toBe('Email already registered');
		});
	});

	describe('FastAPI standard format', () => {
		it('extracts message from detail string', () => {
			const error = { detail: 'Not authenticated' };
			expect(extractErrorMessage(error, 401)).toBe('Not authenticated');
		});
	});

	describe('Pydantic validation errors', () => {
		it('extracts messages from detail array with msg', () => {
			const error = {
				detail: [
					{ loc: ['body', 'email'], msg: 'Invalid email format', type: 'value_error' },
					{ loc: ['body', 'password'], msg: 'Too short', type: 'value_error' }
				]
			};
			expect(extractErrorMessage(error, 422)).toBe('Invalid email format; Too short');
		});

		it('extracts messages from detail array with message', () => {
			const error = {
				detail: [{ message: 'Field required' }]
			};
			expect(extractErrorMessage(error, 422)).toBe('Field required');
		});

		it('stringifies non-string entries', () => {
			const error = {
				detail: [{ loc: ['body'], type: 'missing' }]
			};
			const result = extractErrorMessage(error, 422);
			expect(result).toContain('loc');
			expect(result).toContain('missing');
		});
	});

	describe('edge cases', () => {
		it.each([
			[null, 500, 'null body'],
			[undefined, 404, 'undefined body'],
			[{}, 400, 'empty object'],
			['string error', 500, 'string body'],
			[123, 500, 'number body'],
			[{ error: { code: 'unknown' } }, 500, 'error object without message']
		])('returns status fallback for %s (%s)', (body, status, _label) => {
			// Fallback goes through the localized ``errors_requestfailed`` — the
			// contract is "status code is surfaced", not the specific wording.
			const msg = extractErrorMessage(body, status);
			expect(msg).toContain(String(status));
			expect(msg.length).toBeGreaterThan(0);
		});
	});
});
