import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
}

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
} from './conversation';

export { escapeCsvCell, buildCsv } from './csv';
export { isMac, downloadBlob } from './browser';
export { toggleSort, type SortDirection } from './sort';
