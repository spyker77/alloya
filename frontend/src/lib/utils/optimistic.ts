export async function optimisticRemove<T>(
	read: () => readonly T[],
	write: (items: T[]) => void,
	match: (item: T) => boolean,
	action: () => Promise<unknown>
): Promise<void> {
	const removed = read().filter(match);
	write(read().filter((item) => !match(item)));
	try {
		await action();
	} catch (error) {
		write([...removed, ...read().filter((item) => !match(item))]); // re-insert only the removed items
		throw error;
	}
}

export async function optimisticPatchItem<T>(
	read: () => readonly T[],
	write: (items: T[]) => void,
	match: (item: T) => boolean,
	patch: Partial<T>,
	action: () => Promise<unknown>
): Promise<void> {
	const prior = read().find(match);
	write(read().map((item) => (match(item) ? { ...item, ...patch } : item)));
	try {
		await action();
	} catch (error) {
		if (prior) write(read().map((item) => (match(item) ? { ...prior } : item))); // restore only the matched item
		throw error;
	}
}
