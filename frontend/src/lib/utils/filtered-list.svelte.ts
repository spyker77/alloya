import { SEARCH_DEBOUNCE_MS } from '$lib/constants';
import { createResource } from '$lib/utils/resource.svelte';

export interface FilteredListResult {
	total: number;
	page: number;
}

export interface FilteredListOptions {
	pageSize: number;
	serverTotal: () => number;
	serverPage: () => number;
	load: (page: number, signal: AbortSignal) => Promise<FilteredListResult | undefined>;
	onError: (err: unknown) => string;
}

export interface FilteredList {
	readonly page: number;
	readonly total: number;
	readonly totalPages: number;
	readonly error: string;
	readonly isLoading: boolean;
	readonly isPending: boolean;
	search(): void;
	apply(): Promise<void>;
	goTo(target: number): Promise<void>;
	reload(): Promise<void>;
	refreshAfterRemoval(): Promise<void>;
	dispose(): void;
}

export function createFilteredList(options: FilteredListOptions): FilteredList {
	let page = $state(options.serverPage());
	let total = $state(options.serverTotal());
	let controller: AbortController | null = null;
	let debounce: ReturnType<typeof setTimeout> | null = null;

	$effect.pre(() => {
		page = options.serverPage();
		total = options.serverTotal();
	});

	function abandonInFlight(): void {
		controller?.abort();
		controller = null;
	}

	const resource = createResource(
		async () => {
			abandonInFlight(); // a newer query supersedes whatever is still in flight
			controller = new AbortController();
			const result = await options.load(page, controller.signal);
			if (controller.signal.aborted || !result) return;
			total = result.total;
			page = result.page;
		},
		{
			onError: (err) => (err instanceof Error && err.name === 'AbortError' ? '' : options.onError(err))
		}
	);

	function cancelPending(): void {
		if (debounce === null) return;
		clearTimeout(debounce);
		debounce = null;
	}

	async function reload(): Promise<void> {
		cancelPending();
		await resource.run();
	}

	async function refreshAfterRemoval(): Promise<void> {
		await reload();
		const last = Math.max(1, Math.ceil(total / options.pageSize));
		if (page > last) await goTo(last); // deleting the last row of the last page strands the view
	}

	async function apply(): Promise<void> {
		page = 1; // a changed filter invalidates the offset
		await reload();
	}

	function search(): void {
		cancelPending();
		abandonInFlight();
		debounce = setTimeout(() => void apply(), SEARCH_DEBOUNCE_MS);
	}

	async function goTo(target: number): Promise<void> {
		const last = Math.max(1, Math.ceil(total / options.pageSize));
		if (target < 1 || target > last || target === page) return;
		page = target;
		await reload();
	}

	function dispose(): void {
		cancelPending();
		abandonInFlight();
	}

	return {
		get page() {
			return page;
		},
		get total() {
			return total;
		},
		get totalPages() {
			return Math.max(1, Math.ceil(total / options.pageSize));
		},
		get error() {
			return resource.error;
		},
		get isLoading() {
			return resource.isLoading;
		},
		get isPending() {
			return resource.isPending;
		},
		search,
		apply,
		goTo,
		reload,
		refreshAfterRemoval,
		dispose
	};
}
