import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

/** Tailwind class merger — clsx + tailwind-merge. Used by every UI primitive. */
export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
}

/**
 * Extract a human-readable message from a caught error.
 * Use in catch blocks to avoid repeating `err instanceof Error ? err.message : fallback`.
 */
export function getErrorMessage(err: unknown, fallback: string): string {
	return err instanceof Error ? err.message : fallback;
}

export {
	minorToMajor,
	formatCost,
	formatCostMinor,
	formatNumber,
	formatLatency,
	parseUTCDate,
	formatDate,
	formatDateISO,
	formatDateShort,
	formatChartLabel,
	formatChartTooltip,
	isValidE164,
	formatDuration,
	formatDurationLong,
	formatRelativeTime,
	type DateFormatStyle
} from './format';

export {
	isConversationMessage,
	isWhisperMessage,
	getWhisperText,
	computeMessageOffset,
	computeAllOffsets,
	findActiveMessageIndex,
	buildMoodSyncData,
	type MessageOffset
} from './messages';

export { escapeCsvCell, buildCsv } from './csv';
export { isMac, downloadBlob } from './browser';
export { toggleSort, type SortDirection } from './sort';
