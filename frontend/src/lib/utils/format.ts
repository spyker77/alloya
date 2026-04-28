import { type ChartGranularity } from '$lib/constants';
import { plural } from '$lib/i18n/plural';
import { getLocale } from '$lib/i18n/runtime';

/** Convert minor currency units (kopecks, cents) to major units (rubles, dollars). */
export function minorToMajor(amount: number): number {
	return amount / 100;
}

/**
 * Format a cost value with the correct currency symbol and locale formatting.
 * Uses Intl.NumberFormat for locale-aware symbol placement (e.g. 1,23 € vs €1.23).
 *
 * @param fractionDigits — override for maximumFractionDigits (e.g. 0 for whole-number pricing).
 */
export function formatCost(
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

/**
 * Format a cost value that arrives from the backend in minor currency
 * units (kopecks for RUB, cents for EUR/USD).
 *
 * The backend's money-field convention is integer minor-units end to
 * end — ``Call.billed_cost``, ``AnalyticsSummary.total_cost``,
 * ``CampaignStatsResponse.total_cost``, etc. This wrapper divides by
 * 100 and forwards to {@link formatCost} so call sites don't have to
 * wrap every argument in ``minorToMajor`` themselves.
 */
export function formatCostMinor(
	minorAmount: number | null | undefined,
	currency: string = 'RUB',
	fractionDigits?: number
): string {
	const major = minorAmount === null || minorAmount === undefined ? undefined : minorToMajor(minorAmount);
	return formatCost(major, currency, fractionDigits);
}

/**
 * Format an integer or decimal number with the active locale's thousands
 * and decimal separators. Russian uses a non-breaking thin space for
 * thousands and a comma for decimals (e.g. 1 000, 74,5), so plain
 * ``Number.toLocaleString()`` (which defaults to the host's locale and
 * often produces "1,000" / "74.5") is wrong for this product.
 */
export function formatNumber(value: number | null | undefined, fractionDigits?: number): string {
	if (value === null || value === undefined) return '—';
	return new Intl.NumberFormat(getLocale(), {
		...(fractionDigits !== undefined && {
			minimumFractionDigits: fractionDigits,
			maximumFractionDigits: fractionDigits
		})
	}).format(value);
}

/**
 * Format a latency value in milliseconds into a human-readable string.
 * Values under 1000ms display as e.g. "450ms", values ≥1000ms as e.g. "1.2s".
 */
export function formatLatency(ms: number | null | undefined): string {
	if (ms === null || ms === undefined) return '—';
	if (ms < 1000) return `${Math.round(ms)}ms`;
	return `${(ms / 1000).toFixed(1)}s`;
}

/**
 * Parse an ISO date string as UTC.
 * The backend returns timezone-aware ISO strings (e.g. "2026-02-15T09:00:00+00:00").
 * As a safety net, strings without a timezone indicator get "Z" appended
 * so `new Date()` interprets them as UTC rather than local time.
 */
export function parseUTCDate(dateString: string): Date {
	if (!/[Z+-]\d{0,2}:?\d{0,2}$/.test(dateString)) {
		return new Date(dateString + 'Z');
	}
	return new Date(dateString);
}

export type DateFormatStyle = 'short' | 'medium' | 'long' | 'full' | 'precise';

const DATE_FORMAT_OPTIONS: Record<DateFormatStyle, Intl.DateTimeFormatOptions> = {
	short: {
		month: 'short',
		day: 'numeric',
		hour: '2-digit',
		minute: '2-digit'
	},
	medium: {
		month: 'short',
		day: 'numeric',
		year: 'numeric',
		hour: '2-digit',
		minute: '2-digit'
	},
	long: {
		weekday: 'short',
		month: 'short',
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
		month: 'short',
		day: 'numeric',
		year: 'numeric',
		hour: '2-digit',
		minute: '2-digit',
		second: '2-digit',
		fractionalSecondDigits: 3
	}
};

/**
 * Formats a date string in the app's current locale.
 * @param dateString - ISO date string
 * @param style - Format style: 'short', 'medium', 'long', 'full', or 'precise'
 */
export function formatDate(dateString: string, style: DateFormatStyle = 'medium'): string {
	const options = DATE_FORMAT_OPTIONS[style];
	return parseUTCDate(dateString).toLocaleDateString(getLocale(), options);
}

/**
 * Format a `Date` (or ISO string) as a bare `YYYY-MM-DD` string using the UTC
 * calendar day. Centralises the `.toISOString().split('T')[0]` idiom so every
 * callsite (CSV exports, sitemap, API date-range filters) stays consistent.
 */
export function formatDateISO(date: Date | string): string {
	const d = typeof date === 'string' ? parseUTCDate(date) : date;
	return d.toISOString().split('T')[0];
}

/**
 * Format a date as a short locale-aware display string (e.g. "15 Apr" or
 * "15 Apr 2026" when `includeYear` is true). For chart axis labels, tooltip
 * headers, and compact timeline rows.
 */
export function formatDateShort(dateString: string, includeYear = false): string {
	return parseUTCDate(dateString).toLocaleDateString(getLocale(), {
		day: 'numeric',
		month: 'short',
		...(includeYear && { year: 'numeric' })
	});
}

/**
 * Compact chart axis label keyed off the bucket granularity (NOT the user-facing
 * period name). For ``day`` we show a weekday abbreviation when the chart is
 * short (≤ 7 bars, the week view) and switch to ``d MMM`` once the chart spans
 * multiple weeks (the month view) — repeating "вс пн вт …" four times across
 * 30 bars gives the user no temporal anchor. ``week`` shows month+day (week
 * start), ``month`` shows a month abbreviation. Driven by the actual bucket
 * size returned by the API so labels match what each bar represents.
 */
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

/**
 * Tooltip header for chart hover state. ``day`` shows weekday + month + day,
 * ``week`` shows a 7-day range, ``month`` shows month + year. Symmetric with
 * ``formatChartLabel`` — both keyed off the bucket size, not the period name.
 */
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

/**
 * Validates if a phone number is in E.164 format.
 * E.164: + followed by country code and number, 7-15 digits total.
 * Examples: +74951234567, +79161234567, +78007005060
 */
export function isValidE164(phoneNumber: string): boolean {
	return E164_REGEX.test(phoneNumber);
}

/**
 * Formats a duration in seconds to a human-readable Russian string.
 * @param seconds - Duration in seconds (can be null)
 * @param style - 'short' (e.g., "5:30"), 'long' (e.g., "5м 30с"), or 'full' (e.g., "1ч 5м")
 */
export function formatDuration(seconds: number | null | undefined, style: 'short' | 'long' | 'full' = 'long'): string {
	if (seconds === null || seconds === undefined) return '—';

	const totalSeconds = Math.floor(seconds);

	if (style === 'short') {
		const mins = Math.floor(totalSeconds / 60);
		const secs = totalSeconds % 60;
		return `${mins}:${secs.toString().padStart(2, '0')}`;
	}

	// For 'long' and 'full' styles
	if (totalSeconds < 60) return `${totalSeconds}с`;

	const minutes = Math.floor(totalSeconds / 60);
	const secs = totalSeconds % 60;

	if (minutes < 60) {
		return secs > 0 ? `${minutes}м ${secs}с` : `${minutes}м`;
	}

	const hours = Math.floor(minutes / 60);
	const mins = minutes % 60;

	if (style === 'full' || hours > 0) {
		if (mins > 0) return `${hours}ч ${mins}м`;
		return `${hours}ч`;
	}

	return `${minutes}м ${secs}с`;
}

/**
 * Formats a duration in seconds to a verbose Russian string with full words and proper
 * pluralization. Use for labels where readability beats compactness (e.g., slider values).
 * For dense contexts (tables, KPI cards) prefer formatDuration().
 * Examples: 30 → "30 секунд", 300 → "5 минут", 90 → "1 минута 30 секунд".
 *
 * Russian pluralisation is delegated to ``$lib/i18n/plural`` (Intl.PluralRules) —
 * a single source of truth for the whole app. The forms themselves live here
 * because they're scoped to duration units; routing them through the message
 * catalogue would add nine keys for three units × three forms without payoff.
 */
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
		parts.push(`${minutes} ${plural(minutes, { one: 'минута', few: 'минуты', many: 'минут', other: 'минут' })}`);
	if (secs > 0)
		parts.push(`${secs} ${plural(secs, { one: 'секунда', few: 'секунды', many: 'секунд', other: 'секунд' })}`);
	return parts.join(' ');
}

/**
 * Formats a relative time string (e.g., "5 minutes ago") using the native Intl API.
 */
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
