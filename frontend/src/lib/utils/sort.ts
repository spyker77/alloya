export type SortDirection = 'asc' | 'desc';

/**
 * Generic sort toggle helper. Returns the new sort state.
 * @param currentColumn - Currently sorted column
 * @param currentDirection - Current sort direction
 * @param newColumn - Column being clicked
 * @param dateColumns - Columns that should default to descending (e.g., date columns)
 */
export function toggleSort<T extends string>(
	currentColumn: T | null,
	currentDirection: SortDirection,
	newColumn: T,
	dateColumns: T[] = []
): { column: T; direction: SortDirection } {
	if (currentColumn === newColumn) {
		// Same column - toggle direction
		return {
			column: newColumn,
			direction: currentDirection === 'asc' ? 'desc' : 'asc'
		};
	} else {
		// New column - start with desc for date columns, asc for others
		return {
			column: newColumn,
			direction: dateColumns.includes(newColumn) ? 'desc' : 'asc'
		};
	}
}
