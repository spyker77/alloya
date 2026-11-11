import { SEARCH_DEBOUNCE_MS } from '#lib/constants.js';
import { createResource } from '#lib/utils/resource.svelte.js';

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
	let requestedPage = options.serverPage();
	let error = $state('');
	let debounce = $state<ReturnType<typeof setTimeout> | null>(null);

	$effect.pre(() => {
		requestedPage = options.serverPage();
		page = requestedPage;
		total = options.serverTotal();
	});

	const resource = createResource(
		async (signal) => {
			const result = await options.load(requestedPage, signal);
			if (signal.aborted || !result) return;
			total = result.total;
			page = result.page;
			requestedPage = result.page;
			error = '';
		},
		{
			onError: (err) => {
				error = err instanceof Error && err.name === 'AbortError' ? '' : options.onError(err);
				return error;
			}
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
		if (page > last) await goTo(last);
	}

	async function apply(): Promise<void> {
		requestedPage = 1;
		await reload();
	}

	function search(): void {
		cancelPending();
		resource.reset();
		debounce = setTimeout(() => void apply(), SEARCH_DEBOUNCE_MS);
	}

	async function goTo(target: number): Promise<void> {
		const last = Math.max(1, Math.ceil(total / options.pageSize));
		if (target < 1 || target > last || target === page) return;
		requestedPage = target;
		await reload();
	}

	function dispose(): void {
		error = '';
		cancelPending();
		resource.reset();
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
			return error;
		},
		get isLoading() {
			return debounce !== null || resource.isLoading;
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
