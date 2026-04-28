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
