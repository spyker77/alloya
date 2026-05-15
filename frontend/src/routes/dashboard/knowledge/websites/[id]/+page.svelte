<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { onMount } from 'svelte';
	import { deletePage, getPage, listPages, refreshPage, triggerCrawl, updatePage } from '$lib/api/generated';
	import type {
		WebsiteSourceResponse as WebsiteSource,
		WebsitePageResponse as WebsitePage,
		WebsitePageDetailResponse as WebsitePageDetail
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Badge } from '$lib/components/ui/badge';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '$lib/components/ui/table';
	import { cn, formatDate, formatNumber, getErrorMessage } from '$lib/utils';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Switch } from '$lib/components/ui/switch';
	import { MarkdownEditor } from '$lib/components/ui/markdown-editor';
	import { PageHeader } from '$lib/components/ui/page-header';
	import {
		Globe,
		ExternalLink,
		Lock,
		LockOpen,
		RefreshCw,
		RotateCcw,
		Trash2,
		Pencil,
		ChevronRight
	} from 'lucide-svelte';
	import { KnowledgeDocumentStatus, WebsiteSourceStatus } from '$lib/constants';
	import { Alert } from '$lib/components/ui/alert';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { createResource } from '$lib/utils/resource.svelte';

	let { data } = $props();

	// Source + pages state — synced with route data via $effect.pre
	let source: WebsiteSource = $state(null!);
	let pages: WebsitePage[] = $state([]);
	$effect.pre(() => {
		source = data.source;
		pages = data.pages;
	});

	// Page editor state
	let editingPage = $state<WebsitePageDetail | null>(null);
	let editContent = $state('');
	let editIsLocked = $state(false);
	let pendingOpenPageId = $state<string | null>(null);

	// Delete page state
	let showDeletePageConfirm = $state<string | null>(null);
	let isDeletingPage = $state<string | null>(null);

	// Refresh page state
	let refreshingPage = $state<string | null>(null);

	// Crawl progress state (single source, so nullable object instead of Record)
	let crawlProgress = $state<{ pages_crawled: number; max_pages: number } | null>(null);

	// Pages sorted by path for tree hierarchy
	const sortedPages = $derived.by(() => {
		if (!pages) return pages;
		return [...pages].sort((a, b) => a.path.localeCompare(b.path));
	});

	// Derive parent path: "/about/team" → "/about", "/" → null
	function getParentPath(path: string): string | null {
		const trimmed = path.replace(/\/$/, '');
		const idx = trimmed.lastIndexOf('/');
		if (idx <= 0) return trimmed === '' ? null : '/';
		return trimmed.substring(0, idx);
	}

	// Set of all page paths for quick lookup
	const allPaths = $derived(new Set(pages.map((pg) => pg.path)));

	// Set of paths that have at least one child page AND exist as actual pages
	// (phantom parents like "/" when no root page exists are excluded)
	const parentPaths = $derived.by(() => {
		const parents = new Set<string>();
		for (const pg of pages) {
			const parent = getParentPath(pg.path);
			if (parent !== null && allPaths.has(parent)) parents.add(parent);
		}
		return parents;
	});

	function getVisualDepth(path: string): number {
		let depth = 0;
		let current = getParentPath(path);
		while (current !== null) {
			if (allPaths.has(current)) depth++;
			current = getParentPath(current);
		}
		return depth;
	}

	// Collapsed state — all parents collapsed by default
	let collapsedPaths = $state<Set<string>>(new Set());
	let treeInitialized = $state(false);

	$effect(() => {
		if (parentPaths.size > 0 && !treeInitialized) {
			collapsedPaths = new Set(parentPaths);
			treeInitialized = true;
		}
	});

	function toggleCollapse(path: string) {
		const next = new Set(collapsedPaths);
		if (next.has(path)) {
			next.delete(path);
		} else {
			next.add(path);
		}
		collapsedPaths = next;
	}

	function expandAll() {
		collapsedPaths = new Set();
	}

	function collapseAll() {
		collapsedPaths = new Set(parentPaths);
	}

	// A page is visible if none of its existing ancestor pages are collapsed
	function isPageVisible(pg: WebsitePage): boolean {
		let current = getParentPath(pg.path);
		while (current !== null) {
			if (allPaths.has(current) && collapsedPaths.has(current)) return false;
			current = getParentPath(current);
		}
		return true;
	}

	// Final list for rendering: filter by collapse visibility
	const visiblePages = $derived(sortedPages.filter(isPageVisible));

	const openPageAction = createResource(
		async () => {
			if (!pendingOpenPageId) return;
			const detail = await getPage({
				path: { source_id: source.id, page_id: pendingOpenPageId },
				throwOnError: true
			});
			editingPage = detail;
			editContent = detail.content ?? '';
			editIsLocked = detail.is_locked;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoloadpages()) }
	);

	const savePageAction = createResource(
		async () => {
			if (!editingPage) return;
			const updated = await updatePage({
				path: { source_id: source.id, page_id: editingPage.id },
				body: { content: editContent, is_locked: editIsLocked },
				throwOnError: true
			});
			pages = pages.map((p) =>
				p.id === updated.id ? { ...p, is_locked: updated.is_locked, status: updated.status } : p
			);
			editingPage = null;
			toast.success(m.toasts_pageupdated());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoupdatepage()) }
	);

	$effect(() => {
		if (openPageAction.error) toast.error(openPageAction.error);
	});
	$effect(() => {
		if (savePageAction.error) toast.error(savePageAction.error);
	});

	function handleOpenEditor(page: WebsitePage) {
		pendingOpenPageId = page.id;
		void openPageAction.run();
	}

	function handleSavePage() {
		void savePageAction.run();
	}

	async function handleDeletePage(pageId: string) {
		isDeletingPage = pageId;
		try {
			await deletePage({ path: { source_id: source.id, page_id: pageId }, throwOnError: true });
			pages = pages.filter((p) => p.id !== pageId);
			source = { ...source, page_count: source.page_count - 1 };
			showDeletePageConfirm = null;
			toast.success(m.toasts_pagedeleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodeletepage()));
		} finally {
			isDeletingPage = null;
		}
	}

	async function handleRefreshPage(pageId: string) {
		refreshingPage = pageId;
		try {
			await refreshPage({ path: { source_id: source.id, page_id: pageId }, throwOnError: true });
			pages = pages.map((p) => (p.id === pageId ? { ...p, status: KnowledgeDocumentStatus.PROCESSING } : p));
			toast.success(m.toasts_pagerefreshstarted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtorefreshpage()));
		} finally {
			refreshingPage = null;
		}
	}

	async function handleRecrawl() {
		try {
			await triggerCrawl({ path: { source_id: source.id }, throwOnError: true });
			source = { ...source, status: WebsiteSourceStatus.CRAWLING };
			toast.success(m.toasts_websitecrawlstarted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocrawlwebsite()));
		}
	}

	function getDepthIndent(depth: number): string {
		return `${depth * 1.25}rem`;
	}

	function decodePath(path: string): string {
		try {
			return decodeURIComponent(path);
		} catch {
			return path;
		}
	}

	onMount(() => {
		const unsubCrawlComplete = liveWebSocket.on('website_crawl_complete', (event) => {
			if (event.website_source_id === source.id) {
				source = {
					...source,
					status: WebsiteSourceStatus.IDLE,
					page_count: event.page_count,
					last_crawled_at: new Date().toISOString(),
					error_message: null
				};
				crawlProgress = null;
				// Reload pages to get the updated list
				loadPages();
			}
		});

		const unsubCrawlFailed = liveWebSocket.on('website_crawl_failed', (event) => {
			if (event.website_source_id === source.id) {
				source = { ...source, status: WebsiteSourceStatus.FAILED, error_message: event.error };
				crawlProgress = null;
			}
		});

		const unsubCrawlStarted = liveWebSocket.on('website_crawl_started', (event) => {
			if (event.website_source_id === source.id) {
				source = { ...source, status: WebsiteSourceStatus.CRAWLING, error_message: null };
				crawlProgress = null;
			}
		});

		const unsubCrawlProgress = liveWebSocket.on('website_crawl_progress', (event) => {
			if (event.website_source_id === source.id) {
				crawlProgress = {
					pages_crawled: event.pages_crawled,
					max_pages: event.max_pages
				};
			}
		});

		// Document status events — update page status when their knowledge doc finishes processing
		const unsubDocReady = liveWebSocket.on('document_ready', (event) => {
			pages = pages.map((p) =>
				p.knowledge_document_id === event.document_id ? { ...p, status: KnowledgeDocumentStatus.READY } : p
			);
		});

		const unsubDocFailed = liveWebSocket.on('document_failed', (event) => {
			pages = pages.map((p) =>
				p.knowledge_document_id === event.document_id ? { ...p, status: KnowledgeDocumentStatus.FAILED } : p
			);
		});

		const unsubReconnect = liveWebSocket.on('reconnected', () => {
			loadPages();
		});

		return () => {
			unsubCrawlComplete();
			unsubCrawlFailed();
			unsubCrawlStarted();
			unsubCrawlProgress();
			unsubDocReady();
			unsubDocFailed();
			unsubReconnect();
		};
	});

	async function loadPages() {
		try {
			const res = await listPages({ path: { source_id: source.id }, throwOnError: true });
			pages = res.items;
		} catch {
			// Silently fail on background refreshes
		}
	}
</script>

<DashboardPageMeta title={source?.name ?? m.knowledge_title()} />

<div class="space-y-8">
	<!-- Header -->
	<PageHeader backHref="/dashboard/knowledge?tab=websites" title={source.name}>
		{#snippet descriptionExtra()}
			<a
				href={source.url}
				target="_blank"
				rel="noopener noreferrer"
				class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-sm transition-colors"
			>
				{source.url}
				<ExternalLink class="h-3 w-3" />
			</a>
		{/snippet}
		{#snippet actions()}
			<Button variant="outline" onclick={handleRecrawl} disabled={source.status === WebsiteSourceStatus.CRAWLING}>
				<RotateCcw class="mr-2 h-4 w-4" />
				{m.knowledge_websiterecrawl()}
			</Button>
		{/snippet}
	</PageHeader>

	<!-- Crawl progress banner -->
	{#if source.status === WebsiteSourceStatus.CRAWLING}
		<Alert variant="warning">
			<div class="flex items-center gap-3">
				<Spinner size="sm" />
				<span class="text-sm font-medium">
					{#if crawlProgress}
						{m.knowledge_websitecrawling({
							pages_crawled: crawlProgress.pages_crawled,
							max_pages: crawlProgress.max_pages
						})}
					{:else}
						{m.knowledge_websitecrawlstarting()}
					{/if}
				</span>
			</div>
		</Alert>
	{/if}

	<!-- Crawl error banner -->
	{#if source.status === WebsiteSourceStatus.FAILED && source.error_message}
		<Alert variant="error">
			<p class="text-sm font-medium">{m.knowledge_websitecrawlerrortitle()}</p>
			<p class="mt-1 text-sm">{source.error_message}</p>
		</Alert>
	{/if}

	<!-- Pages Card -->
	<Card>
		<CardHeader>
			<CardTitle>{m.knowledge_pagestitle()}</CardTitle>
			<CardDescription>{m.knowledge_pagesdescription({ name: source.name })}</CardDescription>
		</CardHeader>
		<CardContent>
			{#if pages.length === 0}
				<div class="py-8 text-center">
					<div class="bg-primary/15 mx-auto mb-6 flex h-20 w-20 items-center justify-center rounded-2xl">
						<Globe class="text-primary h-10 w-10" strokeWidth={1.5} />
					</div>
					<h3 class="text-foreground text-xl font-semibold">{m.knowledge_nopages()}</h3>
					<p class="text-muted-foreground mt-2">{m.knowledge_nopageshint()}</p>
				</div>
			{:else}
				<!-- Mobile card view (flat list — no tree controls on small screens) -->
				<div class="space-y-3 md:hidden">
					{#each sortedPages as pg (pg.id)}
						<Card class="cursor-pointer" onclick={() => handleOpenEditor(pg)}>
							<CardContent class="p-4">
								<div class="flex items-start justify-between">
									<div class="min-w-0 flex-1">
										<div class="flex items-center gap-2">
											{#if pg.is_locked}
												<Lock class="text-warning h-4 w-4 shrink-0" />
											{/if}
											<span class="truncate font-medium">
												{pg.title ?? decodePath(pg.path)}
											</span>
										</div>
										<p class="text-muted-foreground mt-1 truncate text-xs">
											{decodePath(pg.path)}
										</p>
									</div>
								</div>
								<div class="text-muted-foreground mt-2 flex flex-wrap items-center gap-3 text-sm">
									{#if pg.status === KnowledgeDocumentStatus.READY}
										<Badge variant="success">{m.knowledge_statusready()}</Badge>
									{:else if pg.status === KnowledgeDocumentStatus.PROCESSING}
										<Badge variant="warning">{m.knowledge_statusprocessing()}</Badge>
									{:else}
										<Badge variant="destructive">{m.knowledge_statusfailed()}</Badge>
									{/if}
									{#if pg.word_count !== null}
										<span class="text-muted-foreground text-xs"
											>{formatNumber(pg.word_count)} {m.knowledge_pagewordcount().toLowerCase()}</span
										>
									{/if}
								</div>
								{#if pg.last_crawled_at}
									<div class="text-muted-foreground mt-2 text-xs">
										{formatDate(pg.last_crawled_at)}
									</div>
								{/if}
								<div class="mt-3 flex gap-2" role="presentation" onclick={(e: MouseEvent) => e.stopPropagation()}>
									<Button
										variant="outline"
										size="sm"
										onclick={() => handleRefreshPage(pg.id)}
										disabled={refreshingPage === pg.id || pg.status === KnowledgeDocumentStatus.PROCESSING}
									>
										<RefreshCw class="mr-1 h-3 w-3 {refreshingPage === pg.id ? 'animate-spin' : ''}" />
										{m.knowledge_pagerefresh()}
									</Button>
									<Button
										variant="ghost"
										size="icon"
										onclick={() => (showDeletePageConfirm = pg.id)}
										aria-label={m.common_delete()}
										class="text-destructive hover:text-destructive hover:bg-destructive/10 ml-auto h-8 w-8"
									>
										<Trash2 class="h-4 w-4" />
									</Button>
								</div>
							</CardContent>
						</Card>
					{/each}
				</div>

				<!-- Desktop table view -->
				{#if parentPaths.size > 0}
					<div class="mb-3 hidden items-center gap-2 md:flex">
						<Button variant="ghost" size="sm" onclick={expandAll}>
							{m.knowledge_expandall()}
						</Button>
						<Button variant="ghost" size="sm" onclick={collapseAll}>
							{m.knowledge_collapseall()}
						</Button>
					</div>
				{/if}
				<div class="hidden md:block">
					<Table>
						<TableHeader>
							<TableRow>
								<TableHead>{m.knowledge_pagecolumntitle()}</TableHead>
								<TableHead>{m.knowledge_pagecolumnstatus()}</TableHead>
								<TableHead>{m.knowledge_pagewordcount()}</TableHead>
								<TableHead>{m.knowledge_pagecolumnlocked()}</TableHead>
								<TableHead>{m.knowledge_pagecolumncrawled()}</TableHead>
								<TableHead class="w-32">{m.common_actions()}</TableHead>
							</TableRow>
						</TableHeader>
						<TableBody>
							{#each visiblePages as pg (pg.id)}
								<TableRow
									class="cursor-pointer"
									onclick={() => (parentPaths.has(pg.path) ? toggleCollapse(pg.path) : handleOpenEditor(pg))}
								>
									<TableCell class="font-medium">
										<div class="flex items-center gap-1" style:padding-left={getDepthIndent(getVisualDepth(pg.path))}>
											{#if parentPaths.has(pg.path)}
												<span class="text-muted-foreground flex h-5 w-5 shrink-0 items-center justify-center">
													<ChevronRight
														class={cn('h-3.5 w-3.5 transition-transform', !collapsedPaths.has(pg.path) && 'rotate-90')}
													/>
												</span>
											{:else}
												<span class="w-5 shrink-0"></span>
											{/if}
											<Globe class="text-muted-foreground h-4 w-4 shrink-0" />
											<div class="min-w-0">
												<span class="block truncate">
													{pg.title ?? decodePath(pg.path)}
												</span>
												<span class="text-muted-foreground block truncate text-xs">{decodePath(pg.path)}</span>
											</div>
										</div>
									</TableCell>
									<TableCell>
										{#if pg.status === KnowledgeDocumentStatus.READY}
											<Badge variant="success">{m.knowledge_statusready()}</Badge>
										{:else if pg.status === KnowledgeDocumentStatus.PROCESSING}
											<Badge variant="warning">{m.knowledge_statusprocessing()}</Badge>
										{:else}
											<Badge variant="destructive">{m.knowledge_statusfailed()}</Badge>
										{/if}
									</TableCell>
									<TableCell>
										<span class="text-muted-foreground text-sm">
											{formatNumber(pg.word_count)}
										</span>
									</TableCell>
									<TableCell>
										{#if pg.is_locked}
											<Lock class="text-warning h-4 w-4" />
										{:else}
											<LockOpen class="text-muted-foreground h-4 w-4" />
										{/if}
									</TableCell>
									<TableCell>
										{#if pg.last_crawled_at}
											{formatDate(pg.last_crawled_at)}
										{:else}
											—
										{/if}
									</TableCell>
									<TableCell>
										<div class="flex items-center" role="presentation" onclick={(e: MouseEvent) => e.stopPropagation()}>
											<Button
												variant="ghost"
												size="icon"
												onclick={() => handleOpenEditor(pg)}
												aria-label={m.common_edit()}
												class="h-9 w-9 shrink-0 p-0"
											>
												<Pencil class="h-4 w-4" />
											</Button>
											<Button
												variant="ghost"
												size="icon"
												onclick={() => handleRefreshPage(pg.id)}
												disabled={refreshingPage === pg.id || pg.status === KnowledgeDocumentStatus.PROCESSING}
												aria-label={m.knowledge_pagerefresh()}
												class="h-9 w-9 shrink-0 p-0"
											>
												<RefreshCw class="h-4 w-4 {refreshingPage === pg.id ? 'animate-spin' : ''}" />
											</Button>
											<Button
												variant="ghost"
												size="icon"
												onclick={() => (showDeletePageConfirm = pg.id)}
												aria-label={m.common_delete()}
												class="text-destructive hover:text-destructive hover:bg-destructive/10 h-9 w-9 shrink-0 p-0"
											>
												<Trash2 class="h-4 w-4" />
											</Button>
										</div>
									</TableCell>
								</TableRow>
							{/each}
						</TableBody>
					</Table>
				</div>
			{/if}
		</CardContent>
	</Card>
</div>

<!-- ============================================ -->
<!-- Delete Page Confirm Modal -->
<!-- ============================================ -->
<Dialog
	open={showDeletePageConfirm !== null}
	title={m.knowledge_deletedocumenttitle()}
	onOpenChange={(open) => {
		if (!open) showDeletePageConfirm = null;
	}}
>
	<p class="text-muted-foreground mb-6">{m.knowledge_deletedocumentconfirm()}</p>
	<div class="flex justify-end gap-3">
		<Button variant="outline" onclick={() => (showDeletePageConfirm = null)}>
			{m.common_cancel()}
		</Button>
		<Button
			variant="destructive"
			onclick={() => showDeletePageConfirm && handleDeletePage(showDeletePageConfirm)}
			disabled={isDeletingPage !== null}
		>
			{#if isDeletingPage}
				<Spinner size="sm" class="mr-2" />
			{/if}
			{m.common_confirm()}
		</Button>
	</div>
</Dialog>

<!-- ============================================ -->
<!-- Page Content Editor Modal -->
<!-- ============================================ -->
<Dialog
	open={editingPage !== null}
	title={m.knowledge_pageeditortitle()}
	description={m.knowledge_pageeditordesc()}
	onOpenChange={(open) => {
		if (!open) editingPage = null;
	}}
	class="max-w-2xl"
>
	{#if openPageAction.isLoading}
		<div class="flex items-center justify-center py-8">
			<Spinner size="lg" />
		</div>
	{:else if editingPage}
		<div class="space-y-4">
			<!-- Page URL -->
			<div>
				<span class="text-muted-foreground mb-1 block text-sm">
					{m.knowledge_pageurl()}
				</span>
				<a
					href={editingPage.url}
					target="_blank"
					rel="noopener noreferrer"
					class="text-primary inline-flex items-center gap-1 text-sm hover:underline"
				>
					{editingPage.url}
					<ExternalLink class="h-3 w-3" />
				</a>
			</div>

			<!-- Content editor -->
			<div>
				<label for="page-content" class="mb-1.5 block text-sm font-medium">
					{m.knowledge_pagecontent()}
				</label>
				<MarkdownEditor bind:value={editContent} placeholder={m.knowledge_pagecontent()} />
			</div>

			<!-- Lock toggle -->
			<div class="flex items-center justify-between rounded-lg border p-3">
				<div>
					<label for="page-locked" class="text-sm font-medium">
						{m.knowledge_pagelocked()}
					</label>
					<p class="text-muted-foreground text-xs">
						{m.knowledge_pagelockedhint()}
					</p>
				</div>
				<Switch id="page-locked" bind:checked={editIsLocked} />
			</div>
		</div>

		<!-- Footer -->
		<div class="mt-6 flex justify-end gap-3">
			<Button variant="outline" onclick={() => (editingPage = null)}>
				{m.common_cancel()}
			</Button>
			<Button onclick={handleSavePage} disabled={savePageAction.isLoading}>
				{#if savePageAction.isLoading}
					<Spinner size="sm" class="mr-2" />
				{/if}
				{m.common_save()}
			</Button>
		</div>
	{/if}
</Dialog>
