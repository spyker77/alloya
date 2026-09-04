export type SortDirection = 'asc' | 'desc';

export function toggleSort<T extends string>(
	currentColumn: T | null,
	currentDirection: SortDirection,
	newColumn: T,
	dateColumns: T[] = []
): { column: T; direction: SortDirection } {
	if (currentColumn === newColumn) {
		return {
			column: newColumn,
			direction: currentDirection === 'asc' ? 'desc' : 'asc'
		};
	} else {
		return {
			column: newColumn,
			direction: dateColumns.includes(newColumn) ? 'desc' : 'asc'
		};
	}
}

export function applySortDirection(comparison: number, direction: SortDirection): number {
	return direction === 'desc' ? -comparison : comparison;
}

export function compareNullableNumbers(
	a: number | null | undefined,
	b: number | null | undefined,
	direction: SortDirection
): number {
	const aMissing = a === null || a === undefined;
	const bMissing = b === null || b === undefined;
	if (aMissing && bMissing) return 0;
	if (aMissing) return 1;
	if (bMissing) return -1;
	return applySortDirection(a - b, direction);
}
