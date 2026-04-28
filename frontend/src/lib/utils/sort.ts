export type SortDirection = 'asc' | 'desc';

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
