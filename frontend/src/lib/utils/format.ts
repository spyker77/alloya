import { type ChartGranularity } from '#lib/constants.js';
import { plural } from '#lib/i18n/plural.js';
import { getLocale } from '#lib/i18n/runtime.js';

export function minorToMajor(amount: number): number {
	return amount / 100;
}

export function currencySymbol(currency: string): string {
	return (
		new Intl.NumberFormat(getLocale(), {
			style: 'currency',
			currency,
			currencyDisplay: 'narrowSymbol'
		})
			.formatToParts(0)
			.find((part) => part.type === 'currency')?.value ?? currency
	);
}

export function formatCostMajor(
	amount: number | null | undefined,
	currency: string = 'RUB',
	fractionDigits?: number
): string {
	return new Intl.NumberFormat(getLocale(), {
		style: 'currency',
		currency,
		currencyDisplay: 'narrowSymbol',
		...(fractionDigits !== undefined && { maximumFractionDigits: fractionDigits })
	}).format(amount ?? 0);
}

export function formatCostMinor(
	minorAmount: number | null | undefined,
	currency: string = 'RUB',
	fractionDigits?: number
): string {
	const major = minorAmount === null || minorAmount === undefined ? undefined : minorToMajor(minorAmount);
	return formatCostMajor(major, currency, fractionDigits);
}

export function formatPriceMajor(amount: number | null | undefined, currency: string = 'RUB'): string {
	const value = amount ?? 0;
	return formatCostMajor(value, currency, Number.isInteger(value) ? 0 : 2);
}

export function formatPriceMinor(minorAmount: number | null | undefined, currency: string = 'RUB'): string {
	const major = minorAmount === null || minorAmount === undefined ? undefined : minorToMajor(minorAmount);
	return formatPriceMajor(major, currency);
}

export function formatNumber(value: number | null | undefined, fractionDigits?: number): string {
	if (value === null || value === undefined) return '—';
	return new Intl.NumberFormat(getLocale(), {
		...(fractionDigits !== undefined && {
			minimumFractionDigits: fractionDigits,
			maximumFractionDigits: fractionDigits
		})
	}).format(value);
}

export function formatLatency(ms: number | null | undefined): string {
	if (ms === null || ms === undefined) return '—';
	const locale = getLocale();
	if (ms < 1000) {
		return new Intl.NumberFormat(locale, {
			style: 'unit',
			unit: 'millisecond',
			unitDisplay: 'short'
		}).format(Math.round(ms));
	}
	return new Intl.NumberFormat(locale, {
		style: 'unit',
		unit: 'second',
		unitDisplay: 'short',
		maximumFractionDigits: 1
	}).format(ms / 1000);
}

export function parseUTCDate(dateString: string): Date {
	if (!/[Z+-]\d{0,2}:?\d{0,2}$/.test(dateString)) {
		return new Date(dateString + 'Z');
	}
	return new Date(dateString);
}

export type DateFormatStyle = 'date' | 'short' | 'medium' | 'long' | 'full' | 'precise';

const DATE_FORMAT_OPTIONS: Record<DateFormatStyle, Intl.DateTimeFormatOptions> = {
	date: {
		month: 'long',
		day: 'numeric',
		year: 'numeric'
	},
	short: {
		month: 'long',
		day: 'numeric',
		hour: '2-digit',
		minute: '2-digit'
	},
	medium: {
		month: 'long',
		day: 'numeric',
		year: 'numeric',
		hour: '2-digit',
		minute: '2-digit'
	},
	long: {
		weekday: 'short',
		month: 'long',
		day: 'numeric',
		year: 'numeric',
		hour: '2-digit',
		minute: '2-digit',
		second: '2-digit'
	},
	full: {
		weekday: 'long',
		month: 'long',
		day: 'numeric',
		year: 'numeric',
		hour: '2-digit',
		minute: '2-digit',
		second: '2-digit'
	},
	precise: {
		month: 'long',
		day: 'numeric',
		year: 'numeric',
		hour: '2-digit',
		minute: '2-digit',
		second: '2-digit',
		fractionalSecondDigits: 3
	}
};

export function withoutYearSuffix(value: string): string {
	return value.replace(/\s?г\.$/, '');
}

export function formatDate(dateString: string, style: DateFormatStyle = 'medium'): string {
	const { hour, minute, second, fractionalSecondDigits, ...dateOptions } = DATE_FORMAT_OPTIONS[style];
	const date = parseUTCDate(dateString);
	const day = withoutYearSuffix(date.toLocaleDateString(getLocale(), dateOptions));
	if (hour === undefined) return day;
	return `${day}, ${date.toLocaleTimeString(getLocale(), { hour, minute, second, fractionalSecondDigits })}`;
}

export function formatTime(dateString: string): string {
	return parseUTCDate(dateString).toLocaleTimeString(getLocale(), { hour: '2-digit', minute: '2-digit' });
}

export function formatMessageTime(dateString: string): string {
	return parseUTCDate(dateString).toLocaleTimeString(getLocale(), {
		hour: '2-digit',
		minute: '2-digit',
		second: '2-digit'
	});
}

export function formatDateISO(date: Date | string): string {
	const d = typeof date === 'string' ? parseUTCDate(date) : date;
	return d.toISOString().split('T')[0];
}

export function todayLocalISO(daysAgo = 0): string {
	const d = new Date();
	d.setDate(d.getDate() - daysAgo);
	const month = String(d.getMonth() + 1).padStart(2, '0');
	const day = String(d.getDate()).padStart(2, '0');
	return `${d.getFullYear()}-${month}-${day}`;
}

export function formatDateShort(dateString: string, includeYear = false): string {
	return withoutYearSuffix(
		parseUTCDate(dateString).toLocaleDateString(getLocale(), {
			day: 'numeric',
			month: 'long',
			...(includeYear && { year: 'numeric' })
		})
	);
}

export function formatChartLabel(dateString: string, granularity: ChartGranularity, totalBars = 0): string {
	const locale = getLocale();
	const date = parseUTCDate(dateString);
	if (granularity === 'day') {
		if (totalBars > 7) {
			return date.toLocaleDateString(locale, { day: 'numeric', month: 'short' });
		}
		return date.toLocaleDateString(locale, { weekday: 'short' });
	}
	if (granularity === 'week') {
		return date.toLocaleDateString(locale, { month: 'short', day: 'numeric' });
	}
	return date.toLocaleDateString(locale, { month: 'short' });
}

export function formatChartTooltip(dateString: string, granularity: ChartGranularity): string {
	const locale = getLocale();
	const date = parseUTCDate(dateString);
	if (granularity === 'day') {
		return date.toLocaleDateString(locale, { weekday: 'long', month: 'short', day: 'numeric' });
	}
	if (granularity === 'week') {
		const endDate = new Date(date);
		endDate.setDate(endDate.getDate() + 6);
		const start = date.toLocaleDateString(locale, { month: 'short', day: 'numeric' });
		const end = endDate.toLocaleDateString(locale, { month: 'short', day: 'numeric' });
		return `${start} - ${end}`;
	}
	return date.toLocaleDateString(locale, { month: 'long', year: 'numeric' });
}

const E164_REGEX = /^\+[1-9]\d{6,14}$/;

export function isValidE164(phoneNumber: string): boolean {
	return E164_REGEX.test(phoneNumber);
}

export function formatDuration(seconds: number | null | undefined, style: 'short' | 'long' = 'long'): string {
	if (seconds === null || seconds === undefined) return '—';

	const totalSeconds = Math.floor(seconds);

	if (style === 'short') {
		const mins = Math.floor(totalSeconds / 60);
		const secs = totalSeconds % 60;
		return `${mins}:${secs.toString().padStart(2, '0')}`;
	}

	if (totalSeconds < 60) return `${totalSeconds}с`;

	const minutes = Math.floor(totalSeconds / 60);
	const secs = totalSeconds % 60;

	if (minutes < 60) {
		return secs > 0 ? `${minutes}м ${secs}с` : `${minutes}м`;
	}

	const hours = Math.floor(minutes / 60);
	const mins = minutes % 60;

	if (hours > 0) {
		if (mins > 0) return `${hours}ч ${mins}м`;
		return `${hours}ч`;
	}

	return `${minutes}м ${secs}с`;
}

export function formatDurationLong(seconds: number | null | undefined): string {
	if (seconds === null || seconds === undefined) return '—';
	const total = Math.floor(seconds);
	if (total === 0) return '0 секунд';

	const hours = Math.floor(total / 3600);
	const minutes = Math.floor((total % 3600) / 60);
	const secs = total % 60;

	const parts: string[] = [];
	if (hours > 0) parts.push(`${hours} ${plural(hours, { one: 'час', few: 'часа', many: 'часов', other: 'часов' })}`);
	if (minutes > 0)
		parts.push(`${minutes} ${plural(minutes, { one: 'минуту', few: 'минуты', many: 'минут', other: 'минут' })}`);
	if (secs > 0)
		parts.push(`${secs} ${plural(secs, { one: 'секунду', few: 'секунды', many: 'секунд', other: 'секунд' })}`);
	return parts.join(' ');
}

export function formatRelativeTime(dateString: string): string {
	const diffMs = Date.now() - parseUTCDate(dateString).getTime();
	const diffMins = Math.floor(diffMs / 60000);
	const diffHours = Math.floor(diffMs / 3600000);
	const diffDays = Math.floor(diffMs / 86400000);

	const locale = getLocale();
	const rtf = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });

	if (diffMins < 1) return rtf.format(0, 'minute');
	if (diffMins < 60) return rtf.format(-diffMins, 'minute');
	if (diffHours < 24) return rtf.format(-diffHours, 'hour');
	if (diffDays < 7) return rtf.format(-diffDays, 'day');

	return parseUTCDate(dateString).toLocaleDateString(locale, {
		month: 'short',
		day: 'numeric',
		year: 'numeric'
	});
}

export function formatFileSize(bytes: number): string {
	if (bytes < 1024) return `${bytes} B`;
	if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
	if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
	return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

const GRAPHEME_SEGMENTER =
	typeof Intl !== 'undefined' && 'Segmenter' in Intl
		? new Intl.Segmenter(undefined, { granularity: 'grapheme' })
		: null;

export function toGraphemes(value: string): string[] {
	if (!GRAPHEME_SEGMENTER) return Array.from(value);
	return Array.from(GRAPHEME_SEGMENTER.segment(value), (s) => s.segment);
}

export function formatRuPhone(e164: string): string {
	const d = e164.replace(/\D/g, '');
	if (d.length === 11 && (d[0] === '7' || d[0] === '8')) {
		return `+7 ${d.slice(1, 4)} ${d.slice(4, 7)}-${d.slice(7, 9)}-${d.slice(9, 11)}`;
	}
	return e164;
}
