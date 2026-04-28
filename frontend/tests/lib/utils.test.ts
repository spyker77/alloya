import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import {
	cn,
	formatDuration,
	formatDurationLong,
	formatLatency,
	formatCost,
	formatCostMinor,
	formatDateShort,
	formatDateISO,
	formatChartLabel,
	formatChartTooltip,
	formatNumber,
	isValidE164,
	minorToMajor,
	toggleSort,
	formatDate,
	formatRelativeTime,
	parseUTCDate,
	escapeCsvCell,
	buildCsv,
	buildMoodSyncData,
	downloadBlob,
	getErrorMessage,
	isMac,
	isConversationMessage,
	isWhisperMessage,
	getWhisperText,
	computeMessageOffset,
	computeAllOffsets,
	findActiveMessageIndex
} from '$lib/utils';
import { Speaker } from '$lib/constants';

describe('cn', () => {
	it('merges class names', () => {
		expect(cn('px-2', 'py-1')).toBe('px-2 py-1');
	});

	it('deduplicates conflicting Tailwind classes', () => {
		expect(cn('px-2', 'px-4')).toBe('px-4');
	});

	it('handles conditional classes', () => {
		expect(cn('base', false, 'text-sm')).toBe('base text-sm');
	});

	it('returns empty string for no inputs', () => {
		expect(cn()).toBe('');
	});
});

describe('getErrorMessage', () => {
	it('returns message from Error instance', () => {
		expect(getErrorMessage(new Error('Something broke'), 'fallback')).toBe('Something broke');
	});

	it('returns fallback for non-Error values', () => {
		expect(getErrorMessage('string error', 'fallback')).toBe('fallback');
		expect(getErrorMessage(42, 'fallback')).toBe('fallback');
		expect(getErrorMessage(null, 'fallback')).toBe('fallback');
		expect(getErrorMessage(undefined, 'fallback')).toBe('fallback');
	});

	it('returns fallback for plain objects', () => {
		expect(getErrorMessage({ code: 500 }, 'fallback')).toBe('fallback');
	});
});

describe('formatDuration', () => {
	it.each([null, undefined])('returns em dash for %s', (input) => {
		expect(formatDuration(input)).toBe('—');
	});

	it.each([
		[0, '0с'],
		[45, '45с'],
		[65, '1м 5с'],
		[90, '1м 30с'],
		[120, '2м'],
		[3600, '1ч'],
		[3660, '1ч 1м'],
		[7200, '2ч']
	])('long style: %ds → %s', (seconds, expected) => {
		expect(formatDuration(seconds, 'long')).toBe(expected);
	});

	it.each([
		[0, '0:00'],
		[5, '0:05'],
		[65, '1:05'],
		[600, '10:00'],
		[3661, '61:01']
	])('short style: %ds → %s', (seconds, expected) => {
		expect(formatDuration(seconds, 'short')).toBe(expected);
	});

	it('floors fractional seconds', () => {
		expect(formatDuration(65.9, 'long')).toBe('1м 5с');
		expect(formatDuration(59.9, 'long')).toBe('59с');
	});
});

describe('formatLatency', () => {
	it('returns em dash for null', () => {
		expect(formatLatency(null)).toBe('—');
	});

	it('returns em dash for undefined', () => {
		expect(formatLatency(undefined)).toBe('—');
	});

	it('formats zero milliseconds', () => {
		expect(formatLatency(0)).toBe('0ms');
	});

	it('formats sub-second values as milliseconds', () => {
		expect(formatLatency(450.3)).toBe('450ms');
		expect(formatLatency(1)).toBe('1ms');
		expect(formatLatency(999)).toBe('999ms');
	});

	it('rounds fractional milliseconds', () => {
		expect(formatLatency(450.4)).toBe('450ms');
		expect(formatLatency(450.5)).toBe('451ms');
		expect(formatLatency(999.9)).toBe('1000ms');
	});

	it('formats values >= 1 second with one decimal', () => {
		expect(formatLatency(1000)).toBe('1.0s');
		expect(formatLatency(1234.5)).toBe('1.2s');
		expect(formatLatency(2500)).toBe('2.5s');
	});
});

describe('formatCost', () => {
	it('formats zero amount', () => {
		const result = formatCost(0, 'RUB');
		expect(result).toContain('0');
	});

	it('formats null as zero', () => {
		const result = formatCost(null, 'RUB');
		expect(result).toContain('0');
	});

	it('formats undefined as zero', () => {
		const result = formatCost(undefined, 'RUB');
		expect(result).toContain('0');
	});

	it('formats RUB amounts with correct symbol', () => {
		const result = formatCost(9900, 'RUB');
		expect(result).toMatch(/₽|руб|RUB/);
		expect(result).toContain('9');
	});

	it('formats EUR amounts with correct symbol', () => {
		const result = formatCost(9.0, 'EUR');
		expect(result).toContain('€');
		expect(result).toContain('9');
	});

	it('formats USD amounts with correct symbol', () => {
		const result = formatCost(12.5, 'USD');
		expect(result).toContain('$');
		expect(result).toContain('12');
	});

	it('defaults to RUB when no currency specified', () => {
		const result = formatCost(5);
		expect(result).toMatch(/₽|руб|RUB/);
	});

	it('handles small fractional amounts', () => {
		const result = formatCost(0.0025, 'RUB');
		expect(result).toMatch(/₽|руб|RUB/);
		// Intl.NumberFormat rounds to 2 decimal places by default
		expect(result).toContain('0');
	});

	it('uses the app locale for decimal separator', () => {
		// Single-locale app → Russian formatting: comma as decimal separator.
		const result = formatCost(1234.56, 'RUB');
		expect(result).toContain(',');
	});

	it('respects fractionDigits parameter', () => {
		const result = formatCost(9.123456, 'RUB', 0);
		// With 0 fraction digits, should not contain decimal portion
		expect(result).not.toMatch(/[.,]\d+/);
	});
});

describe('isValidE164', () => {
	it('validates correct E.164 numbers', () => {
		expect(isValidE164('+14155551234')).toBe(true);
		expect(isValidE164('+442071234567')).toBe(true);
		expect(isValidE164('+33123456789')).toBe(true);
		expect(isValidE164('+493075678147')).toBe(true);
	});

	it('rejects numbers without + prefix', () => {
		expect(isValidE164('14155551234')).toBe(false);
		expect(isValidE164('442071234567')).toBe(false);
	});

	it('rejects numbers starting with +0', () => {
		expect(isValidE164('+0123456789')).toBe(false);
	});

	it('rejects numbers that are too short', () => {
		expect(isValidE164('+12345')).toBe(false);
		expect(isValidE164('+1234567')).toBe(true); // 7 digits is minimum
	});

	it('rejects numbers that are too long', () => {
		expect(isValidE164('+1234567890123456')).toBe(false); // 16 digits
		expect(isValidE164('+123456789012345')).toBe(true); // 15 digits is max
	});

	it('rejects numbers with non-numeric characters', () => {
		expect(isValidE164('+1-415-555-1234')).toBe(false);
		expect(isValidE164('+1 415 555 1234')).toBe(false);
		expect(isValidE164('+1(415)5551234')).toBe(false);
	});
});

describe('toggleSort', () => {
	it('toggles direction when clicking same column', () => {
		const result = toggleSort<'name' | 'date'>('name', 'asc', 'name');
		expect(result).toEqual({ column: 'name', direction: 'desc' });

		const result2 = toggleSort<'name' | 'date'>('name', 'desc', 'name');
		expect(result2).toEqual({ column: 'name', direction: 'asc' });
	});

	it('starts with asc for non-date columns', () => {
		const result = toggleSort<'name' | 'date'>('date', 'desc', 'name');
		expect(result).toEqual({ column: 'name', direction: 'asc' });
	});

	it('starts with desc for date columns', () => {
		const result = toggleSort<'name' | 'date'>('name', 'asc', 'date', ['date']);
		expect(result).toEqual({ column: 'date', direction: 'desc' });
	});

	it('handles null current column', () => {
		const result = toggleSort<'name' | 'date'>(null, 'asc', 'name');
		expect(result).toEqual({ column: 'name', direction: 'asc' });
	});
});

describe('formatDate', () => {
	// Single-locale (ru-RU) — ru short months: "янв.", "февр.", "мар.", "апр.", "мая", "июн.",
	// "июл.", "авг.", "сент.", "окт.", "нояб.", "дек."
	it('formats date with default medium style (Russian month abbreviation + year)', () => {
		const result = formatDate('2024-01-15T10:30:00Z');
		expect(result.toLowerCase()).toContain('янв');
		expect(result).toContain('15');
		expect(result).toContain('2024');
	});

	it('supports the ``short`` style (no year)', () => {
		const result = formatDate('2024-01-15T10:30:00Z', 'short');
		expect(result).toContain('15');
		expect(result).not.toContain('2024');
	});

	it('supports the ``long`` style (adds weekday + seconds)', () => {
		const result = formatDate('2024-01-15T10:30:00Z', 'long');
		// Russian weekday short form for Monday (Jan 15 2024 is Mon UTC) → "пн"
		expect(result.toLowerCase()).toMatch(/пн|вт|ср|чт|пт|сб|вс/);
	});
});

describe('formatRelativeTime', () => {
	function minutesAgo(n: number): string {
		return new Date(Date.now() - n * 60_000).toISOString();
	}

	// App is single-locale (ru-RU). Russian Intl.RelativeTimeFormat strings
	// include "минут" / "час" / "день" / "сейчас" etc.
	it('returns "сейчас" / near-zero form for <1 min ago', () => {
		const result = formatRelativeTime(new Date(Date.now() - 30_000).toISOString());
		// Not a formatted date string — no month abbreviation.
		expect(result.toLowerCase()).not.toMatch(/янв|февр|мар|апр|мая|июн|июл|авг|сент|окт|нояб|дек/);
	});

	it('returns relative minutes for <60 min (Russian "мин")', () => {
		const result = formatRelativeTime(minutesAgo(5));
		expect(result).toContain('5');
		expect(result.toLowerCase()).toContain('мин');
	});

	it('returns relative hours for <24h (Russian "час")', () => {
		const result = formatRelativeTime(minutesAgo(120));
		expect(result).toContain('2');
		expect(result.toLowerCase()).toContain('час');
	});

	it('returns relative days for <7d (Russian)', () => {
		// Intl.RelativeTimeFormat with ``numeric: 'auto'`` returns named forms for -1/-2
		// ("вчера" / "позавчера") and numeric forms for -3+ ("3 дня назад"). Assert the
		// day-bucket path by using a count that triggers the numeric form.
		const result = formatRelativeTime(minutesAgo(60 * 24 * 3));
		expect(result).toContain('3');
		expect(result.toLowerCase()).toMatch(/дн/);
	});

	it('falls back to formatted date for >=7d', () => {
		const old = new Date(Date.now() - 30 * 86_400_000).toISOString();
		const result = formatRelativeTime(old);
		// Must be a date — contains no relative-time markers.
		expect(result.toLowerCase()).not.toMatch(/\bмин\b|\bчас\b|\bдн\b/);
	});
});

describe('parseUTCDate', () => {
	it('appends Z to naive ISO strings', () => {
		const d = parseUTCDate('2024-01-15T10:30:00');
		expect(d.toISOString()).toBe('2024-01-15T10:30:00.000Z');
	});

	it('preserves Z suffix', () => {
		const d = parseUTCDate('2024-01-15T10:30:00Z');
		expect(d.toISOString()).toBe('2024-01-15T10:30:00.000Z');
	});

	it('preserves +00:00 offset', () => {
		const d = parseUTCDate('2024-01-15T10:30:00+00:00');
		expect(d.toISOString()).toBe('2024-01-15T10:30:00.000Z');
	});

	it('preserves non-UTC offset', () => {
		const d = parseUTCDate('2024-01-15T10:30:00+02:00');
		expect(d.toISOString()).toBe('2024-01-15T08:30:00.000Z');
	});

	it('handles naive strings with milliseconds', () => {
		const d = parseUTCDate('2024-01-15T10:30:00.123');
		expect(d.toISOString()).toBe('2024-01-15T10:30:00.123Z');
	});
});

// --- CSV Export ---

describe('escapeCsvCell', () => {
	it('wraps plain text in quotes', () => {
		expect(escapeCsvCell('hello')).toBe('"hello"');
	});

	it('escapes internal double quotes', () => {
		expect(escapeCsvCell('say "hello"')).toBe('"say ""hello"""');
	});

	it('handles empty string', () => {
		expect(escapeCsvCell('')).toBe('""');
	});

	it('handles commas (no special escaping needed, wrapping suffices)', () => {
		expect(escapeCsvCell('a,b,c')).toBe('"a,b,c"');
	});

	it('handles newlines inside cell', () => {
		expect(escapeCsvCell('line1\nline2')).toBe('"line1\nline2"');
	});

	it('handles multiple quotes in a row', () => {
		expect(escapeCsvCell('""')).toBe('""""""');
	});
});

describe('buildCsv', () => {
	// UTF-8 byte-order mark prepended by buildCsv. We strip it in
	// assertions so the test bodies stay readable; the BOM is asserted
	// separately in the dedicated test below.
	const BOM = '﻿';

	it('builds header-only CSV for empty rows', () => {
		const result = buildCsv(['Имя', 'Возраст'], []);
		expect(result).toBe(`${BOM}"Имя","Возраст"`);
	});

	it('builds complete CSV with headers and rows', () => {
		const result = buildCsv(
			['Имя', 'Город'],
			[
				['Иван', 'Москва'],
				['Анна', 'Санкт-Петербург']
			]
		);
		// CRLF separators per RFC 4180.
		const lines = result.replace(BOM, '').split('\r\n');
		expect(lines).toHaveLength(3);
		expect(lines[0]).toBe('"Имя","Город"');
		expect(lines[1]).toBe('"Иван","Москва"');
		expect(lines[2]).toBe('"Анна","Санкт-Петербург"');
	});

	it('prepends a UTF-8 BOM so Excel opens Cyrillic correctly', () => {
		const result = buildCsv(['Имя'], [['Иван']]);
		// First three bytes when encoded as UTF-8 are EF BB BF — same
		// thing in JS as the U+FEFF character at position 0.
		expect(result.charCodeAt(0)).toBe(0xfeff);
	});

	it('escapes commas in headers as well as cells', () => {
		const result = buildCsv(['Стоимость, ₽'], [['100']]);
		expect(result).toContain('"Стоимость, ₽"');
	});

	it('escapes special characters in row data', () => {
		const result = buildCsv(['Note'], [['He said "hi"']]);
		expect(result).toContain('"He said ""hi"""');
	});

	it('handles single column', () => {
		const result = buildCsv(['Status'], [['active'], ['inactive']]);
		const lines = result.replace(BOM, '').split('\r\n');
		expect(lines[1]).toBe('"active"');
		expect(lines[2]).toBe('"inactive"');
	});
});

// --- Audio-Transcript Sync ---

describe('isConversationMessage', () => {
	it('returns true for caller', () => {
		expect(isConversationMessage({ speaker: Speaker.CALLER })).toBe(true);
	});

	it('returns true for assistant', () => {
		expect(isConversationMessage({ speaker: Speaker.ASSISTANT })).toBe(true);
	});

	it('returns false for system', () => {
		expect(isConversationMessage({ speaker: Speaker.SYSTEM })).toBe(false);
	});

	it('returns false for tool_call', () => {
		expect(isConversationMessage({ speaker: Speaker.TOOL_CALL })).toBe(false);
	});
});

describe('isWhisperMessage', () => {
	it('returns true for system message with [WHISPER] prefix', () => {
		expect(isWhisperMessage({ speaker: Speaker.SYSTEM, content: '[WHISPER] Offer discount' })).toBe(true);
	});

	it('returns false for regular system message', () => {
		expect(isWhisperMessage({ speaker: Speaker.SYSTEM, content: 'Transferring call to +123' })).toBe(false);
	});

	it('returns false for caller message with whisper-like content', () => {
		expect(isWhisperMessage({ speaker: Speaker.CALLER, content: '[WHISPER] text' })).toBe(false);
	});

	it('returns false for assistant message', () => {
		expect(isWhisperMessage({ speaker: Speaker.ASSISTANT, content: '[WHISPER] text' })).toBe(false);
	});

	it('returns false when content is just the prefix without space', () => {
		expect(isWhisperMessage({ speaker: Speaker.SYSTEM, content: '[WHISPER]no space' })).toBe(false);
	});

	it('returns true for empty whisper text after prefix', () => {
		expect(isWhisperMessage({ speaker: Speaker.SYSTEM, content: '[WHISPER] ' })).toBe(true);
	});
});

describe('getWhisperText', () => {
	it('strips [WHISPER] prefix', () => {
		expect(getWhisperText({ content: '[WHISPER] Offer discount' })).toBe('Offer discount');
	});

	it('returns original content if no prefix', () => {
		expect(getWhisperText({ content: 'Regular message' })).toBe('Regular message');
	});

	it('handles empty text after prefix', () => {
		expect(getWhisperText({ content: '[WHISPER] ' })).toBe('');
	});

	it('handles content that starts with [WHISPER] without space (no strip)', () => {
		expect(getWhisperText({ content: '[WHISPER]no space' })).toBe('[WHISPER]no space');
	});
});

describe('computeMessageOffset', () => {
	it('computes midpoint correctly', () => {
		// Message at 15s into a 30s call, recording is also 30s
		const result = computeMessageOffset('2024-01-01T00:00:15Z', '2024-01-01T00:00:00Z', 30, 30);
		expect(result).toBeCloseTo(15, 1);
	});

	it('scales when wallclock and recording duration differ', () => {
		// 30s wallclock call, 28s recording. Message at 15s wallclock -> 14s recording
		const result = computeMessageOffset('2024-01-01T00:00:15Z', '2024-01-01T00:00:00Z', 30, 28);
		expect(result).toBeCloseTo(14, 1);
	});

	it('clamps negative offset to 0', () => {
		// Message before call start
		const result = computeMessageOffset('2023-12-31T23:59:58Z', '2024-01-01T00:00:00Z', 30, 30);
		expect(result).toBe(0);
	});

	it('clamps offset beyond recording to recordingDuration', () => {
		// Message at 60s into a 30s call with 30s recording
		const result = computeMessageOffset('2024-01-01T00:01:00Z', '2024-01-01T00:00:00Z', 30, 30);
		expect(result).toBe(30);
	});

	it('uses scale=1 when wallclock is 0', () => {
		const result = computeMessageOffset('2024-01-01T00:00:05Z', '2024-01-01T00:00:00Z', 0, 30);
		// rawOffset=5, scale=1, clamped to [0, 30]
		expect(result).toBeCloseTo(5, 1);
	});
});

describe('computeAllOffsets', () => {
	const callStart = '2024-01-01T00:00:00Z';
	const callEnd = '2024-01-01T00:00:30Z';
	const recordingDuration = 30;

	it('prefers audio_offset_ms when available', () => {
		const messages = [
			{ created_at: '2024-01-01T00:00:05Z', audio_offset_ms: 3000 },
			{ created_at: '2024-01-01T00:00:15Z', audio_offset_ms: 12000 }
		];
		const result = computeAllOffsets(messages, callStart, callEnd, recordingDuration);
		expect(result).toEqual([
			{ index: 0, offsetSeconds: 3 },
			{ index: 1, offsetSeconds: 12 }
		]);
	});

	it('falls back to wall-clock when audio_offset_ms is null', () => {
		const messages = [
			{ created_at: '2024-01-01T00:00:10Z', audio_offset_ms: null },
			{ created_at: '2024-01-01T00:00:20Z', audio_offset_ms: null }
		];
		const result = computeAllOffsets(messages, callStart, callEnd, recordingDuration);
		expect(result[0].offsetSeconds).toBeCloseTo(10, 1);
		expect(result[1].offsetSeconds).toBeCloseTo(20, 1);
	});

	it('handles mixed messages (some with offset, some without)', () => {
		const messages = [
			{ created_at: '2024-01-01T00:00:05Z', audio_offset_ms: 4000 },
			{ created_at: '2024-01-01T00:00:20Z', audio_offset_ms: null }
		];
		const result = computeAllOffsets(messages, callStart, callEnd, recordingDuration);
		expect(result[0].offsetSeconds).toBe(4);
		expect(result[1].offsetSeconds).toBeCloseTo(20, 1);
	});

	it('returns empty array for empty messages', () => {
		const result = computeAllOffsets([], callStart, callEnd, recordingDuration);
		expect(result).toEqual([]);
	});

	it('uses recordingDuration as wallclock when callEndedAt is null', () => {
		const messages = [{ created_at: '2024-01-01T00:00:15Z', audio_offset_ms: null }];
		const result = computeAllOffsets(messages, callStart, null, recordingDuration);
		// wallclockDuration = recordingDuration = 30, scale = 1
		expect(result[0].offsetSeconds).toBeCloseTo(15, 1);
	});

	it('handles messages without audio_offset_ms property', () => {
		const messages = [{ created_at: '2024-01-01T00:00:10Z' }];
		const result = computeAllOffsets(messages, callStart, callEnd, recordingDuration);
		expect(result[0].offsetSeconds).toBeCloseTo(10, 1);
	});
});

describe('findActiveMessageIndex', () => {
	it('returns -1 for empty offsets', () => {
		expect(findActiveMessageIndex([], 5)).toBe(-1);
	});

	it('returns -1 when currentTime is before first offset', () => {
		const offsets = [
			{ index: 0, offsetSeconds: 3 },
			{ index: 1, offsetSeconds: 10 }
		];
		expect(findActiveMessageIndex(offsets, 1)).toBe(-1);
	});

	it('returns last index whose offset <= currentTime', () => {
		const offsets = [
			{ index: 0, offsetSeconds: 0 },
			{ index: 1, offsetSeconds: 5 },
			{ index: 2, offsetSeconds: 10 },
			{ index: 3, offsetSeconds: 15 }
		];
		expect(findActiveMessageIndex(offsets, 7)).toBe(1);
		expect(findActiveMessageIndex(offsets, 12)).toBe(2);
	});

	it('returns that index on exact boundary', () => {
		const offsets = [
			{ index: 0, offsetSeconds: 0 },
			{ index: 1, offsetSeconds: 5 },
			{ index: 2, offsetSeconds: 10 }
		];
		expect(findActiveMessageIndex(offsets, 5)).toBe(1);
		expect(findActiveMessageIndex(offsets, 10)).toBe(2);
	});

	it('returns last index when all offsets <= currentTime', () => {
		const offsets = [
			{ index: 0, offsetSeconds: 0 },
			{ index: 1, offsetSeconds: 5 },
			{ index: 2, offsetSeconds: 10 }
		];
		expect(findActiveMessageIndex(offsets, 100)).toBe(2);
	});
});

describe('formatDateShort', () => {
	// Use UTC noon to avoid timezone-boundary flakiness — parseUTCDate treats
	// naive strings as UTC, then toLocaleDateString applies the default TZ.
	// Single-locale app (ru-RU).
	it('renders day and short month by default', () => {
		const out = formatDateShort('2026-04-15T12:00:00');
		expect(out).toMatch(/15/);
		expect(out.toLowerCase()).toContain('апр');
	});

	it('includes the year when includeYear is true', () => {
		const out = formatDateShort('2026-04-15T12:00:00', true);
		expect(out).toContain('2026');
	});
});

describe('formatChartLabel', () => {
	// Tuesday 2026-04-14 → Russian weekday short "вт", day "14", month "апр".
	it.each([
		['day', /вт/i], // weekday short
		['week', /14/], // day-of-month (week start)
		['month', /апр/i] // month short
	] as const)('%s granularity matches %s', (granularity, matcher) => {
		expect(formatChartLabel('2026-04-14T12:00:00', granularity)).toMatch(matcher);
	});

	it('day granularity with > 7 bars uses day+month so labels do not repeat across weeks', () => {
		// Month view (30 daily bars): weekday abbreviations cycle every 7 bars
		// and lose meaning. With totalBars > 7 we expect a "14 апр"-style label.
		const out = formatChartLabel('2026-04-14T12:00:00', 'day', 30);
		expect(out).toContain('14');
		expect(out.toLowerCase()).toMatch(/апр/);
	});
});

describe('formatChartTooltip', () => {
	it('day renders weekday + month + day (Russian)', () => {
		const out = formatChartTooltip('2026-04-14T12:00:00', 'day');
		expect(out.toLowerCase()).toMatch(/вторник/);
		expect(out.toLowerCase()).toMatch(/апр/);
		expect(out).toContain('14');
	});

	it('week renders a 7-day span starting at the bucket', () => {
		// Apr 14 (Tue) + 6 days = Apr 20 (Mon).
		const out = formatChartTooltip('2026-04-14T12:00:00', 'week');
		expect(out).toContain('14');
		expect(out).toContain('20');
		expect(out).toMatch(/-/); // a dash/hyphen separates the span
	});

	it('month renders full month + year for cross-year clarity', () => {
		const out = formatChartTooltip('2026-04-14T12:00:00', 'month');
		// Russian full month for April is "апрель" (nominative) — may appear as
		// "апрель" or "апрел" depending on grammatical form at render time.
		expect(out.toLowerCase()).toMatch(/апрел/);
		expect(out).toContain('2026');
	});
});

describe('formatDurationLong', () => {
	it.each([null, undefined])('returns "0 секунд" for %s via em-dash path', (input) => {
		expect(formatDurationLong(input)).toBe('—');
	});

	it('returns "0 секунд" exactly for zero', () => {
		expect(formatDurationLong(0)).toBe('0 секунд');
	});

	// Russian plural triads: 1 → "час", 2-4 → "часа", 5+ / 11-14 → "часов".
	it.each([
		[60, '1 минута'],
		[120, '2 минуты'],
		[300, '5 минут'],
		[3600, '1 час'],
		[7200, '2 часа'],
		[18000, '5 часов'],
		[30, '30 секунд'],
		[1, '1 секунда'],
		[2, '2 секунды'],
		[11 * 60, '11 минут'], // 11–14 take genitive plural
		[21 * 60, '21 минута'] // 21, 31, 41… take singular
	])('%d seconds → %s', (seconds, expected) => {
		expect(formatDurationLong(seconds)).toBe(expected);
	});

	it('joins hours, minutes, seconds with a single space', () => {
		// 1h 2m 3s
		expect(formatDurationLong(3723)).toBe('1 час 2 минуты 3 секунды');
	});

	it('floors fractional seconds', () => {
		expect(formatDurationLong(5.9)).toBe('5 секунд');
	});
});

describe('buildMoodSyncData', () => {
	it('returns undefined for empty points array', () => {
		expect(buildMoodSyncData([], () => 0)).toBeUndefined();
	});

	it('nudges duplicate fractions monotonically forward', () => {
		const points = [
			{ score: 0.5, caller_turn_index: 0 },
			{ score: 0.6, caller_turn_index: 1 },
			{ score: 0.7, caller_turn_index: 2 }
		];
		// All points share the same fraction → second and third must each nudge by +0.001.
		const out = buildMoodSyncData(points, () => 0.5)!;
		// Start is already >= 0.01 so the start-extension doesn't add a point here;
		// points should stay length 3 unless the end-extension triggers.
		const fracs = out.fractions;
		for (let i = 1; i < fracs.length; i++) {
			expect(fracs[i]).toBeGreaterThan(fracs[i - 1]);
		}
	});

	it('extends the curve to cover start when first fraction > 0.01', () => {
		const points = [{ score: 0.8, caller_turn_index: 0 }];
		const out = buildMoodSyncData(points, () => 0.5)!;
		expect(out.fractions[0]).toBe(0);
		expect(out.points.length).toBe(points.length + 2); // +1 start, +1 end (last frac 0.5 < 0.99)
	});

	it('does not prepend when first fraction is already near zero', () => {
		const points = [
			{ score: 0.5, caller_turn_index: 0 },
			{ score: 0.9, caller_turn_index: 1 }
		];
		// First at 0 (<= 0.01 → skip prepend), second at 0.99 (< TAIL_THRESHOLD is 0.99, so NOT appended).
		const out = buildMoodSyncData(points, (_, i) => (i === 0 ? 0 : 0.99))!;
		expect(out.points.length).toBe(2);
		expect(out.fractions[0]).toBe(0);
	});

	it('extends the curve to cover end when last fraction < TAIL_THRESHOLD', () => {
		const points = [
			{ score: 0.5, caller_turn_index: 0 },
			{ score: 0.7, caller_turn_index: 1 }
		];
		// First at 0 (no prepend), second at 0.5 (< 0.99 → append duplicate-scored point at 1.0).
		const out = buildMoodSyncData(points, (_, i) => i * 0.5)!;
		expect(out.fractions[out.fractions.length - 1]).toBe(1.0);
		expect(out.points[out.points.length - 1].score).toBe(0.7);
	});
});

describe('downloadBlob', () => {
	const originals: Record<string, unknown> = {};

	beforeEach(() => {
		originals.createObjectURL = URL.createObjectURL;
		originals.revokeObjectURL = URL.revokeObjectURL;
		URL.createObjectURL = vi.fn(() => 'blob:mock-url');
		URL.revokeObjectURL = vi.fn();
	});

	afterEach(() => {
		URL.createObjectURL = originals.createObjectURL as typeof URL.createObjectURL;
		URL.revokeObjectURL = originals.revokeObjectURL as typeof URL.revokeObjectURL;
	});

	it('creates an anchor, triggers it, and revokes the object URL', () => {
		const blob = new Blob(['hello'], { type: 'text/plain' });
		const appendSpy = vi.spyOn(document.body, 'appendChild');
		const removeSpy = vi.spyOn(document.body, 'removeChild');

		downloadBlob(blob, 'greeting.txt');

		expect(URL.createObjectURL).toHaveBeenCalledWith(blob);
		// The anchor should have been appended, clicked, then removed.
		expect(appendSpy).toHaveBeenCalledOnce();
		const anchor = appendSpy.mock.calls[0][0] as HTMLAnchorElement;
		expect(anchor.tagName).toBe('A');
		expect(anchor.getAttribute('download')).toBe('greeting.txt');
		expect(anchor.href).toContain('blob:mock-url');
		expect(removeSpy).toHaveBeenCalledWith(anchor);
		expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-url');
	});
});

describe('isMac', () => {
	const originalNavigator = globalThis.navigator;

	afterEach(() => {
		// jsdom defines navigator as a non-configurable getter; restore via
		// deleteProperty/defineProperty on globalThis to match whatever tests did.
		Object.defineProperty(globalThis, 'navigator', {
			value: originalNavigator,
			configurable: true,
			writable: true
		});
	});

	function setNavigator(partial: Partial<Navigator> & Record<string, unknown>) {
		Object.defineProperty(globalThis, 'navigator', {
			value: partial,
			configurable: true,
			writable: true
		});
	}

	it('returns true when userAgentData.platform is macOS', () => {
		setNavigator({ userAgentData: { platform: 'macOS' } });
		expect(isMac()).toBe(true);
	});

	it('returns false when userAgentData.platform is Windows', () => {
		setNavigator({ userAgentData: { platform: 'Windows' } });
		expect(isMac()).toBe(false);
	});

	it('falls back to navigator.platform when userAgentData is absent', () => {
		setNavigator({ platform: 'MacIntel' } as Partial<Navigator>);
		expect(isMac()).toBe(true);
	});

	it.each(['iPhone', 'iPad', 'iPod'])('recognises %s via fallback', (platform) => {
		setNavigator({ platform } as Partial<Navigator>);
		expect(isMac()).toBe(true);
	});

	it('returns false for Linux via fallback', () => {
		setNavigator({ platform: 'Linux x86_64' } as Partial<Navigator>);
		expect(isMac()).toBe(false);
	});
});

describe('minorToMajor', () => {
	it.each([
		[100, 1],
		[1234, 12.34],
		[0, 0],
		[-500, -5]
	])('%i kopecks → %s rubles', (minor, major) => {
		expect(minorToMajor(minor)).toBe(major);
	});
});

describe('formatCostMinor', () => {
	it('divides by 100 before formatting', () => {
		// 990000 kopecks = 9900 RUB → must contain "9900" or "9 900" (locale spacing).
		const result = formatCostMinor(990000, 'RUB');
		expect(result).toMatch(/9\s?900/);
		expect(result).toMatch(/₽|руб|RUB/);
	});

	it.each([null, undefined])('%s renders as zero, not em-dash', (input) => {
		expect(formatCostMinor(input, 'RUB')).toContain('0');
	});

	it('forwards fractionDigits through to formatCost', () => {
		expect(formatCostMinor(12345, 'RUB', 0)).not.toMatch(/[.,]\d+/);
	});
});

describe('formatNumber', () => {
	it.each([null, undefined])('returns em-dash for %s (distinct from "0")', (input) => {
		expect(formatNumber(input)).toBe('—');
	});

	it('formats whole numbers without decimal noise', () => {
		// Russian locale uses non-breaking space as thousands separator.
		expect(formatNumber(1234)).toMatch(/^1\s?234$/);
	});

	it('respects fractionDigits when provided', () => {
		expect(formatNumber(74.5, 2)).toMatch(/^74,50$/);
	});

	it('omits fraction part when fractionDigits is undefined', () => {
		expect(formatNumber(74)).toBe('74');
	});
});

describe('formatDateISO', () => {
	it('extracts YYYY-MM-DD from a Date in UTC', () => {
		expect(formatDateISO(new Date('2026-04-15T09:00:00Z'))).toBe('2026-04-15');
	});

	it('accepts an ISO string and returns the same UTC calendar day', () => {
		expect(formatDateISO('2026-04-15T23:30:00+02:00')).toBe('2026-04-15');
	});

	it('treats naive ISO strings as UTC (matches parseUTCDate)', () => {
		// "2026-04-15T00:00:00" with no zone → parseUTCDate appends Z → UTC day stays the 15th.
		expect(formatDateISO('2026-04-15T00:00:00')).toBe('2026-04-15');
	});
});
