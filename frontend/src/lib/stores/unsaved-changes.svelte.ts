const flags = $state<Record<string, boolean>>({});

export const unsavedChanges = {
	get hasAny(): boolean {
		for (const id in flags) if (flags[id]) return true;
		return false;
	},
	set(id: string, dirty: boolean): void {
		if (dirty) flags[id] = true;
		else delete flags[id];
	},
	clearAll(): void {
		for (const id in flags) delete flags[id];
	}
};

export function trackUnsaved(id: string, snapshot: () => unknown) {
	let baseline = $state<string | null>(null);
	const dirty = $derived(baseline !== null && JSON.stringify(snapshot()) !== baseline);
	$effect(() => {
		unsavedChanges.set(id, dirty);
		return () => unsavedChanges.set(id, false);
	});
	return {
		get dirty() {
			return dirty;
		},
		capture() {
			baseline = JSON.stringify(snapshot());
		},
		release() {
			baseline = null;
		}
	};
}
