import { describe, expect, it } from 'vitest';

import * as m from '#lib/i18n/messages-dashboard.js';
import { MAX_CAMPAIGN_CONTACTS } from '#lib/constants.js';
import { parseContactsCsv } from '#lib/utils/contacts-csv.js';

const ok = (text: string) => {
	const result = parseContactsCsv(text);
	if (!result.valid) throw new Error(`expected valid, got: ${result.error}`);
	return result.data;
};

describe('parseContactsCsv', () => {
	it('parses phone with optional name', () => {
		const data = ok('+79991234567,Иван Петров\n+79991234568');
		expect(data).toEqual([
			{ phone: '+79991234567', name: 'Иван Петров' },
			{ phone: '+79991234568', name: undefined }
		]);
	});

	it('rejects empty input', () => {
		const result = parseContactsCsv('  \n \n');
		expect(result).toEqual({ valid: false, error: m.campaigns_form_csvempty() });
	});

	it('rejects files over the contact limit before parsing rows', () => {
		const text = Array.from({ length: MAX_CAMPAIGN_CONTACTS + 1 }, () => 'not-even-a-phone').join('\n');
		const result = parseContactsCsv(text);
		expect(result.valid).toBe(false);
		if (!result.valid) expect(result.error).toContain('10');
	});

	it('accepts exactly the contact limit', () => {
		const text = Array.from({ length: MAX_CAMPAIGN_CONTACTS }, (_, i) => `+7999${String(i).padStart(7, '0')}`).join(
			'\n'
		);
		expect(ok(text)).toHaveLength(MAX_CAMPAIGN_CONTACTS);
	});

	it('reports the 1-based line number for an invalid phone', () => {
		const result = parseContactsCsv('+79991234567\nnot-a-phone,Имя');
		expect(result).toEqual({
			valid: false,
			error: m.campaigns_form_csvinvalidphone({ line: 2, phone: 'not-a-phone' })
		});
	});

	it('reports blocked destinations (foreign and premium)', () => {
		const foreign = parseContactsCsv('+12025550123');
		expect(foreign).toEqual({
			valid: false,
			error: m.campaigns_form_csvblockeddestination({ line: 1, phone: '+12025550123' })
		});
		const premium = parseContactsCsv('+79991234567\n+78091234567');
		expect(premium).toEqual({
			valid: false,
			error: m.campaigns_form_csvblockeddestination({ line: 2, phone: '+78091234567' })
		});
	});

	it('dedupes duplicate phones keeping the first occurrence', () => {
		const data = ok('+79991234567,Первый\n+79991234567,Дубль\n+79991234568,Анна');
		expect(data).toEqual([
			{ phone: '+79991234567', name: 'Первый' },
			{ phone: '+79991234568', name: 'Анна' }
		]);
	});

	it('validates before deduping — a malformed duplicate row still errors', () => {
		const result = parseContactsCsv('+79991234567\nbroken\n+79991234567');
		expect(result.valid).toBe(false);
	});

	it('skips blank lines (error line numbers count non-blank lines)', () => {
		const result = parseContactsCsv('+79991234567\n\n\nbad-phone');
		expect(result).toEqual({
			valid: false,
			error: m.campaigns_form_csvinvalidphone({ line: 2, phone: 'bad-phone' })
		});
	});

	it('parses a quoted field containing a comma (the case a naive split corrupted)', () => {
		expect(ok('+79991234567,"Петров, Иван"')).toEqual([{ phone: '+79991234567', name: 'Петров, Иван' }]);
	});

	it('handles RFC-4180 quoting: embedded newline and escaped quotes', () => {
		expect(ok('+79991234567,"строка1\nстрока2"\n+79991234568,"Иван ""Грозный"""')).toEqual([
			{ phone: '+79991234567', name: 'строка1\nстрока2' },
			{ phone: '+79991234568', name: 'Иван "Грозный"' }
		]);
	});

	it('handles CRLF line endings (Excel export)', () => {
		expect(ok('+79991234567,Иван\r\n+79991234568,Анна')).toEqual([
			{ phone: '+79991234567', name: 'Иван' },
			{ phone: '+79991234568', name: 'Анна' }
		]);
	});

	it('strips a UTF-8 BOM from the first field', () => {
		expect(ok('﻿+79991234567,Иван')).toEqual([{ phone: '+79991234567', name: 'Иван' }]);
	});

	it('trims a non-breaking space in front of a phone number', () => {
		expect(ok('\u00A0+79991234567,Иван')).toEqual([{ phone: '+79991234567', name: 'Иван' }]);
	});

	it('skips a line containing only non-breaking space instead of rejecting the file', () => {
		expect(ok('+79991234567,Иван\n\u00A0\n+79991234568,Анна')).toEqual([
			{ phone: '+79991234567', name: 'Иван' },
			{ phone: '+79991234568', name: 'Анна' }
		]);
	});

	it('surfaces a malformed CSV (unclosed quote) as a clear error, not a mis-parse', () => {
		const result = parseContactsCsv('+79991234567,"unclosed');
		expect(result).toEqual({ valid: false, error: m.campaigns_form_csvmalformed() });
	});
});
