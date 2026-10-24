import { createFilteredList, type FilteredList, type FilteredListResult } from '#lib/utils/filtered-list.svelte.js';

export interface FilteredListHarness {
	readonly list: FilteredList;
	reseed(total: number, page: number): void;
	destroy(): void;
}

export function mountFilteredList(
	load: (page: number, signal: AbortSignal) => Promise<FilteredListResult | undefined>,
	seedTotal: number,
	seedPage: number
): FilteredListHarness {
	let total = $state(seedTotal);
	let page = $state(seedPage);
	let list: FilteredList | undefined;
	const dispose = $effect.root(() => {
		list = createFilteredList({
			pageSize: 20,
			serverTotal: () => total,
			serverPage: () => page,
			load,
			onError: () => 'boom'
		});
	});
	return {
		get list() {
			return list!;
		},
		reseed(nextTotal: number, nextPage: number) {
			total = nextTotal;
			page = nextPage;
		},
		destroy: dispose
	};
}
