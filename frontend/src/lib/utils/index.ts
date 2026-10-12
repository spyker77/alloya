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
	formatCostMajor,
	formatCostMinor,
	formatPriceMajor,
	formatPriceMinor,
	currencySymbol,
	formatNumber,
	formatLatency,
	parseUTCDate,
	formatDate,
	formatDateISO,
	todayLocalISO,
	formatDateShort,
	formatTime,
	formatMessageTime,
	formatChartLabel,
	formatChartTooltip,
	isValidE164,
	formatDuration,
	formatDurationLong,
	formatRelativeTime,
	formatFileSize,
	toGraphemes,
	type DateFormatStyle
} from './format';

export {
	isConversationMessage,
	isConversationTurn,
	isDisplayableMessage,
	parseHandover,
	isWhisperMessage,
	groupPositions,
	buildTranscriptRows,
	callCounterparty,
	computeMessageOffset,
	computeAllOffsets,
	findActiveMessageIndex,
	ownTurnIndex,
	resolveTurnPlacement,
	insertBySequence,
	mergeTranscriptRow,
	type PlacementView,
	speakerRole,
	buildMoodSyncData,
	type MessageOffset,
	resolveEndState,
	type CallEndState
} from './conversation';

export { escapeCsvCell, buildCsv, downloadCsv } from './csv';
export { isMac, activateOnKey, copyText, downloadBlob, downloadJson } from './browser';
export { isTypingTarget, isCommandPaletteShortcut, isSidebarShortcut } from './shortcuts';
export { applySortDirection, compareNullableNumbers, toggleSort, type SortDirection } from './sort';
export { blockedDestinationReason, ALLOWED_CALL_PREFIXES } from './destination';
export { parseContactsCsv, type CampaignCsvContact, type ParseContactsCsvResult } from './contacts-csv';
export { deriveRunway, LOW_BALANCE_THRESHOLD_MINOR, type Runway, type RunwayInput } from './runway';
