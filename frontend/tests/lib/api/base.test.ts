import { describe, it, expect } from 'vitest';
import { ApiValidationError, extractFieldErrors, fieldErrorFromMessage, toApiError } from '$lib/api/client';

// These tests lock in the parsing of the backend's two 422 shapes so that the
// form layer keeps getting per-field errors even as the validation middleware
// evolves. The contract we care about:
//
//   - Multi-field 422 → `error.details` is a Pydantic array → every field gets
//     its own message.
//   - Single-field 422 → `error.message` is `"body.<field>: <reason>"` → one
//     entry in fieldErrors.
//   - Non-422 or unparseable → plain `Error`, not `ApiValidationError`.
//
// ``toApiError`` replaces the legacy ``throwForError`` — it now returns the
// typed error rather than throwing, so the hey-api error interceptor can
// forward it to the global ``throwOnError: true`` runtime.

describe('extractFieldErrors', () => {
	it('parses a Pydantic-style error list into a {field: message} map', () => {
		const details = [
			{ loc: ['body', 'email'], msg: 'value is not a valid email address', type: 'value_error' },
			{ loc: ['body', 'password'], msg: 'ensure this value has at least 8 characters', type: 'value_error' }
		];
		expect(extractFieldErrors(details)).toEqual({
			email: 'value is not a valid email address',
			password: 'ensure this value has at least 8 characters'
		});
	});

	it('strips the leading "Value error," prefix Pydantic adds for raise ValueError', () => {
		const details = [{ loc: ['body', 'inn'], msg: 'Value error, ИНН для ИП должен быть 12 цифр', type: 'value_error' }];
		expect(extractFieldErrors(details)).toEqual({
			inn: 'ИНН для ИП должен быть 12 цифр'
		});
	});

	it('uses the last loc segment when there are nested fields', () => {
		const details = [{ loc: ['body', 'items', 0, 'quantity'], msg: 'must be positive' }];
		expect(extractFieldErrors(details)).toEqual({ quantity: 'must be positive' });
	});

	it('keeps the first error per field when duplicates exist', () => {
		const details = [
			{ loc: ['body', 'email'], msg: 'first error' },
			{ loc: ['body', 'email'], msg: 'second error' }
		];
		expect(extractFieldErrors(details)).toEqual({ email: 'first error' });
	});

	it('accepts "message" as an alias for "msg"', () => {
		const details = [{ loc: ['body', 'name'], message: 'Field required' }];
		expect(extractFieldErrors(details)).toEqual({ name: 'Field required' });
	});

	it('skips entries without a usable loc or msg', () => {
		const details = [
			{ loc: ['body'], msg: 'ignored — only `body`' },
			{ loc: ['body', 'email'] }, // missing msg
			null,
			'not an object',
			{ loc: ['body', 'ok'], msg: 'kept' }
		];
		expect(extractFieldErrors(details)).toEqual({ ok: 'kept' });
	});

	it('returns an empty object for non-array input', () => {
		expect(extractFieldErrors(undefined)).toEqual({});
		expect(extractFieldErrors(null)).toEqual({});
		expect(extractFieldErrors('string')).toEqual({});
		expect(extractFieldErrors({ not: 'an array' })).toEqual({});
	});
});

describe('fieldErrorFromMessage', () => {
	it('parses the backend single-error "body.<field>: <msg>" shape', () => {
		expect(fieldErrorFromMessage('body.email: value is not a valid email address')).toEqual({
			email: 'value is not a valid email address'
		});
	});

	it('strips the "Value error," prefix from single-error messages', () => {
		expect(fieldErrorFromMessage('body.inn: Value error, ИНН для ИП должен быть 12 цифр')).toEqual({
			inn: 'ИНН для ИП должен быть 12 цифр'
		});
	});

	it('uses the last path segment for nested fields', () => {
		expect(fieldErrorFromMessage('body.billing.address.zip: invalid format')).toEqual({
			zip: 'invalid format'
		});
	});

	it('returns empty when the message has no colon', () => {
		expect(fieldErrorFromMessage('something went wrong')).toEqual({});
	});

	it('returns empty when the loc path is only "body"', () => {
		expect(fieldErrorFromMessage('body: top-level error')).toEqual({});
	});

	it('returns empty when the message side is blank', () => {
		expect(fieldErrorFromMessage('body.email: ')).toEqual({});
	});
});

describe('toApiError', () => {
	it('returns ApiValidationError for multi-field 422 with a details array', () => {
		const body = {
			error: {
				code: 'validation_error',
				message: 'Validation failed',
				details: [
					{ loc: ['body', 'email'], msg: 'invalid' },
					{ loc: ['body', 'password'], msg: 'too short' }
				]
			}
		};
		const err = toApiError(body, 422);
		expect(err).toBeInstanceOf(ApiValidationError);
		const validationErr = err as ApiValidationError;
		expect(validationErr.fieldErrors).toEqual({
			email: 'invalid',
			password: 'too short'
		});
		expect(validationErr.message).toBe('Validation failed');
	});

	it('returns ApiValidationError for single-field 422 where the message carries the field', () => {
		const body = {
			error: {
				code: 'validation_error',
				message: 'body.inn: Value error, ИНН для ИП должен быть 12 цифр'
			}
		};
		const err = toApiError(body, 422);
		expect(err).toBeInstanceOf(ApiValidationError);
		expect((err as ApiValidationError).fieldErrors).toEqual({
			inn: 'ИНН для ИП должен быть 12 цифр'
		});
	});

	it('falls back to raw Pydantic `detail` array when the error envelope is absent', () => {
		const body = {
			detail: [{ loc: ['body', 'name'], msg: 'Field required' }]
		};
		const err = toApiError(body, 422);
		expect(err).toBeInstanceOf(ApiValidationError);
		expect((err as ApiValidationError).fieldErrors).toEqual({ name: 'Field required' });
	});

	it('returns a plain Error (not ApiValidationError) for 422 with no parseable fields', () => {
		const body = { error: { code: 'validation_error', message: 'something went wrong' } };
		const err = toApiError(body, 422);
		expect(err).toBeInstanceOf(Error);
		expect(err).not.toBeInstanceOf(ApiValidationError);
		expect(err.message).toBe('something went wrong');
	});

	it('returns a plain Error for non-422 statuses and surfaces the backend message', () => {
		const body = {
			error: {
				code: 'quota_exceeded',
				message: 'Your plan allows up to 2 assistants; you already have 2.',
				details: { resource: 'assistants', limit: 2, current: 2 }
			}
		};
		const err = toApiError(body, 403);
		expect(err).toBeInstanceOf(Error);
		expect(err).not.toBeInstanceOf(ApiValidationError);
		expect(err.message).toContain('2 assistants');
	});

	it('returns a plain Error with a status fallback when the body has no message', () => {
		const err = toApiError({}, 500);
		expect(err).toBeInstanceOf(Error);
		// Localized fallback from ``errors_requestfailed`` — ``extractErrorMessage``
		// reads it from the app's single-locale message catalogue.
		expect(err.message).toContain('500');
	});
});
