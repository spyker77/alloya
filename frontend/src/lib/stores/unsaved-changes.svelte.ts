/**
 * Tiny cross-component registry for "unsaved changes" guards.
 *
 * Components with dirty form state call `unsavedChanges.set(id, true/false)`
 * from an `$effect`. Pages that wrap those components read `hasAny` in their
 * own `beforeNavigate` handler and in any in-page navigation shortcuts (e.g.
 * tab switches) to intercept and prompt before discarding changes.
 *
 * We need a store rather than a per-component `beforeNavigate` because the
 * setting-page tabs conditionally mount their children (`{#if activeTab === …}`).
 * That means the dirty component is torn down *before* `goto()` fires during
 * an in-page tab switch, so its local `beforeNavigate` handler never runs.
 */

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
