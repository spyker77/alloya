import { parseUTCDate } from '#lib/utils/format.js';

export type DayGroup<T> = { key: string; date: Date; items: T[] };

export function localDayKey(date: Date): string {
	const month = String(date.getMonth() + 1).padStart(2, '0');
	const day = String(date.getDate()).padStart(2, '0');
	return `${date.getFullYear()}-${month}-${day}`;
}

export function groupByDay<T extends { created_at: string }>(items: T[]): DayGroup<T>[] {
	const groups: DayGroup<T>[] = [];
	for (const item of items) {
		const date = parseUTCDate(item.created_at);
		const key = localDayKey(date);
		const last = groups[groups.length - 1];
		if (last && last.key === key) {
			last.items.push(item);
		} else {
			groups.push({ key, date, items: [item] });
		}
	}
	return groups;
}

export function daysBetween(date: Date, now: Date): number {
	const startOfNow = new Date(now.getFullYear(), now.getMonth(), now.getDate());
	const startOfDate = new Date(date.getFullYear(), date.getMonth(), date.getDate());
	return Math.round((startOfNow.getTime() - startOfDate.getTime()) / 86_400_000);
}
