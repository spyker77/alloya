<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { onMount } from 'svelte';
	import { page } from '$app/stores';
	import { goto } from '$app/navigation';
	import {
		createSource,
		deleteDocument,
		deleteSource,
		downloadDocument as apiDownloadDocument,
		listDocuments,
		listSources,
		triggerCrawl,
		uploadDocument
	} from '$lib/api/generated';
	import type {
		KnowledgeDocumentResponse as KnowledgeDocument,
		WebsiteSourceResponse as WebsiteSource
	} from '$lib/api/generated';
	import { downloadBlob } from '$lib/utils';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Badge } from '$lib/components/ui/badge';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import {
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow,
		SortableTableHead
	} from '$lib/components/ui/table';
	import { formatDate, getErrorMessage, toggleSort, type SortDirection } from '$lib/utils';
	import { Alert } from '$lib/components/ui/alert';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Input } from '$lib/components/ui/input';
	import { Switch } from '$lib/components/ui/switch';
	import { Slider } from '$lib/components/ui/slider';
	import { Select } from '$lib/components/ui/select';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { Pagination } from '$lib/components/ui/pagination';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { Upload, BookOpen, FileText, Trash2, Download, Globe, Plus, RotateCcw, ChevronRight } from 'lucide-svelte';
	import { KnowledgeDocumentStatus, WebsiteSourceStatus } from '$lib/constants';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';

	let { data } = $props();

	// ============================================
	// Tab state
	// ============================================
	type Tab = 'documents' | 'websites';
	let activeTab = $state<Tab>(($page.url.searchParams.get('tab') as Tab) || 'documents');

	function switchTab(tab: Tab) {
		activeTab = tab;
		const url = new URL($page.url);
		if (tab === 'documents') {
			url.searchParams.delete('tab');
		} else {
			url.searchParams.set('tab', tab);
		}
		goto(url.toString(), { replaceState: true, noScroll: true });
	}

	// ============================================
	// Documents state
	// ============================================
	let knowledgeDocs = $state<KnowledgeDocument[]>([]);
	$effect.pre(() => void (knowledgeDocs = data.documents));
	let isLoading = $state(false);
	let error = $state('');
	let isUploading = $state(false);
	let isDeletingDocument = $state<string | null>(null);
	let showDeleteDocConfirm = $state<string | null>(null);
	let dragOver = $state(false);

	// Sorting state
	type DocSortColumn = 'name' | 'size' | 'status' | 'created';
	let docSortColumn = $state<DocSortColumn>('created');
	let docSortDirection = $state<SortDirection>('desc');

	function handleDocSort(column: DocSortColumn) {
		const result = toggleSort(docSortColumn, docSortDirection, column, ['created']);
		docSortColumn = result.column;
		docSortDirection = result.direction;
	}

	const sortedDocs = $derived.by(() => {
		if (!knowledgeDocs || !docSortColumn) return knowledgeDocs;
		return [...knowledgeDocs].sort((a, b) => {
			const dir = docSortDirection === 'asc' ? 1 : -1;
			switch (docSortColumn) {
				case 'name':
					return a.original_filename.localeCompare(b.original_filename) * dir;
				case 'size':
					return (a.file_size - b.file_size) * dir;
				case 'status':
					return a.status.localeCompare(b.status) * dir;
				case 'created':
					return a.created_at.localeCompare(b.created_at) * dir;
				default:
					return 0;
			}
		});
	});

	async function loadDocuments(silent = false) {
		if (silent && isLoading) return;
		if (!silent) isLoading = true;
		try {
			const response = await listDocuments({
				query: { page: 1, page_size: 50, source_type: 'upload' },
				throwOnError: true
			});
			knowledgeDocs = response.items;
		} catch (err) {
			if (!silent) error = getErrorMessage(err, m.errors_failedtoloaddata());
		} finally {
			isLoading = false;
		}
	}

	async function handleFileUpload(files: FileList | null) {
		if (!files || files.length === 0) return;
		isUploading = true;
		let errorCount = 0;
		const failedNames: string[] = [];
		for (const file of files) {
			try {
				const doc = await uploadDocument({ body: { file }, throwOnError: true });
				knowledgeDocs = [doc, ...knowledgeDocs];
			} catch (err) {
				console.error('Upload failed:', err);
				errorCount++;
				failedNames.push(file.name);
			}
		}
		isUploading = false;
		const successCount = files.length - errorCount;
		if (successCount > 0) {
			toast.success(
				m.toasts_documentsuploaded({
					count: successCount,
					label: successCount === 1 ? m.common_document() : m.common_documents()
				})
			);
		}
		if (errorCount > 0) {
			toast.error(
				m.toasts_uploadfaileddetails({
					count: errorCount,
					label: errorCount === 1 ? m.common_file() : m.common_files(),
					names: failedNames.join(', ')
				})
			);
		}
	}

	function handleDrop(e: DragEvent) {
		e.preventDefault();
		dragOver = false;
		handleFileUpload(e.dataTransfer?.files ?? null);
	}

	function handleDragOver(e: DragEvent) {
		e.preventDefault();
		dragOver = true;
	}

	function handleDragLeave() {
		dragOver = false;
	}

	async function handleDeleteDocument(docId: string) {
		isDeletingDocument = docId;
		try {
			await deleteDocument({ path: { document_id: docId }, throwOnError: true });
			knowledgeDocs = knowledgeDocs.filter((d) => d.id !== docId);
			showDeleteDocConfirm = null;
			toast.success(m.toasts_documentdeleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodeletedocument()));
		} finally {
			isDeletingDocument = null;
		}
	}

	async function handleDownloadDocument(doc: KnowledgeDocument) {
		try {
			const { url: presignedUrl } = await apiDownloadDocument({
				path: { document_id: doc.id },
				throwOnError: true
			});
			const response = await fetch(presignedUrl);
			if (!response.ok) throw new Error('Failed to download document');
			const blob = await response.blob();
			const contentDisposition = response.headers.get('Content-Disposition');
			const filenameMatch = contentDisposition?.match(/filename="?(.+?)"?$/);
			const filename = filenameMatch?.[1] ?? doc.original_filename ?? `document_${doc.id}`;
			downloadBlob(blob, filename);
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoloaddata()));
		}
	}

	function formatFileSize(bytes: number): string {
		if (bytes < 1024) return bytes + ' B';
		if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
		return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
	}

	// ============================================
	// Websites state
	// ============================================
	let websiteSources = $state<WebsiteSource[]>([]);
	let isLoadingWebsites = $state(false);

	// Website pagination
	let websitesCurrentPage = $state(1);
	let websitesPageSize = $state(20);
	let websitesTotal = $state(0);
	$effect.pre(() => {
		if (data.websiteSources) websiteSources = data.websiteSources;
		websitesCurrentPage = data.websitesPage ?? 1;
		websitesPageSize = data.websitesPageSize ?? 20;
		websitesTotal = data.websitesTotal ?? 0;
	});
	const websitesTotalPages = $derived(Math.ceil(websitesTotal / websitesPageSize) || 1);
	let showAddWebsite = $state(false);
	let showDeleteWebsiteConfirm = $state<string | null>(null);
	let isDeletingWebsite = $state<string | null>(null);
	let isCreatingWebsite = $state(false);

	// Add Website form state
	let newWebsiteUrl = $state('');
	let newWebsiteName = $state('');
	let showAdvancedOptions = $state(false);
	let newMaxDepth = $state(3);
	let newMaxPages = $state(100);
	let newAutoUpdate = $state(false);
	let newUpdateFrequency = $state('weekly');

	// Website sorting
	type WebsiteSortColumn = 'name' | 'status' | 'pages' | 'crawled';
	let webSortColumn = $state<WebsiteSortColumn>('crawled');
	let webSortDirection = $state<SortDirection>('desc');

	function handleWebSort(column: WebsiteSortColumn) {
		const result = toggleSort(webSortColumn, webSortDirection, column, ['crawled']);
		webSortColumn = result.column;
		webSortDirection = result.direction;
	}

	const sortedWebsites = $derived.by(() => {
		if (!websiteSources || !webSortColumn) return websiteSources;
		return [...websiteSources].sort((a, b) => {
			const dir = webSortDirection === 'asc' ? 1 : -1;
			switch (webSortColumn) {
				case 'name':
					return a.name.localeCompare(b.name) * dir;
				case 'status':
					return a.status.localeCompare(b.status) * dir;
				case 'pages':
					return (a.page_count - b.page_count) * dir;
				case 'crawled':
					return (a.last_crawled_at ?? '').localeCompare(b.last_crawled_at ?? '') * dir;
				default:
					return 0;
			}
		});
	});

	// Crawl progress tracking — updated via WebSocket
	let crawlProgress = $state<Record<string, { pages_crawled: number; max_pages: number }>>({});

	function frequencyToCron(frequency: string): string | null {
		switch (frequency) {
			case 'daily':
				return '0 3 * * *';
			case 'weekly':
				return '0 3 * * 0';
			case 'monthly':
				return '0 3 1 * *';
			default:
				return null;
		}
	}

	async function loadWebsiteSources(silent = false) {
		if (silent && isLoadingWebsites) return;
		if (!silent) isLoadingWebsites = true;
		try {
			const response = await listSources({
				query: { page: websitesCurrentPage, page_size: websitesPageSize },
				throwOnError: true
			});
			websiteSources = response.items;
			websitesTotal = response.total;
			websitesCurrentPage = response.page;
		} catch (err) {
			if (!silent) error = getErrorMessage(err, m.errors_failedtoloaddata());
		} finally {
			isLoadingWebsites = false;
		}
	}

	async function goToWebsitesPage(targetPage: number) {
		if (targetPage < 1 || targetPage > websitesTotalPages) return;
		websitesCurrentPage = targetPage;

		const url = new URL($page.url);
		url.searchParams.set('websites_page', String(targetPage));
		url.searchParams.set('websites_page_size', String(websitesPageSize));
		goto(url.toString(), { replaceState: true, noScroll: true });

		await loadWebsiteSources();
	}

	async function handleCreateWebsite() {
		if (!newWebsiteUrl.trim()) return;
		isCreatingWebsite = true;
		try {
			await createSource({
				body: {
					url: newWebsiteUrl.trim(),
					name: newWebsiteName.trim() || undefined,
					max_depth: newMaxDepth,
					max_pages: newMaxPages,
					cron_expression: newAutoUpdate ? frequencyToCron(newUpdateFrequency) : undefined
				},
				throwOnError: true
			});
			showAddWebsite = false;
			resetAddWebsiteForm();
			toast.success(m.toasts_websitecreated());
			// Reload first page to show the new source
			websitesCurrentPage = 1;
			await loadWebsiteSources();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoaddwebsite()));
		} finally {
			isCreatingWebsite = false;
		}
	}

	function resetAddWebsiteForm() {
		newWebsiteUrl = '';
		newWebsiteName = '';
		showAdvancedOptions = false;
		newMaxDepth = 3;
		newMaxPages = 100;
		newAutoUpdate = false;
		newUpdateFrequency = 'weekly';
	}

	async function handleRecrawl(sourceId: string) {
		try {
			await triggerCrawl({ path: { source_id: sourceId }, throwOnError: true });
			websiteSources = websiteSources.map((s) =>
				s.id === sourceId ? { ...s, status: WebsiteSourceStatus.CRAWLING } : s
			);
			toast.success(m.toasts_websitecrawlstarted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocrawlwebsite()));
		}
	}

	async function handleDeleteWebsite(sourceId: string) {
		isDeletingWebsite = sourceId;
		try {
			await deleteSource({ path: { source_id: sourceId }, throwOnError: true });
			showDeleteWebsiteConfirm = null;
			toast.success(m.toasts_websitedeleted());
			await loadWebsiteSources();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodeletewebsite()));
		} finally {
			isDeletingWebsite = null;
		}
	}

	// ============================================
	// WebSocket event handlers
	// ============================================
	onMount(() => {
		// Document events
		const unsubReady = liveWebSocket.on('document_ready', (event) => {
			knowledgeDocs = knowledgeDocs.map((doc) =>
				doc.id === event.document_id ? { ...doc, status: KnowledgeDocumentStatus.READY } : doc
			);
			toast.success(m.toasts_documentready({ name: event.filename }));
		});

		const unsubFailed = liveWebSocket.on('document_failed', (event) => {
			knowledgeDocs = knowledgeDocs.map((doc) =>
				doc.id === event.document_id ? { ...doc, status: KnowledgeDocumentStatus.FAILED } : doc
			);
			toast.error(m.toasts_documentfailed({ name: event.filename }));
		});

		// Website crawl events
		const unsubCrawlStarted = liveWebSocket.on('website_crawl_started', (event) => {
			websiteSources = websiteSources.map((s) =>
				s.id === event.website_source_id ? { ...s, status: WebsiteSourceStatus.CRAWLING } : s
			);
		});

		const unsubCrawlProgress = liveWebSocket.on('website_crawl_progress', (event) => {
			crawlProgress = {
				...crawlProgress,
				[event.website_source_id]: {
					pages_crawled: event.pages_crawled,
					max_pages: event.max_pages
				}
			};
		});

		const unsubCrawlComplete = liveWebSocket.on('website_crawl_complete', (event) => {
			websiteSources = websiteSources.map((s) =>
				s.id === event.website_source_id
					? {
							...s,
							status: WebsiteSourceStatus.IDLE,
							page_count: event.page_count,
							last_crawled_at: new Date().toISOString()
						}
					: s
			);
			// Clean up progress
			const { [event.website_source_id]: _, ...rest } = crawlProgress;
			crawlProgress = rest;
			toast.success(m.toasts_websitecrawlcomplete({ count: event.page_count }));
		});

		const unsubCrawlFailed = liveWebSocket.on('website_crawl_failed', (event) => {
			websiteSources = websiteSources.map((s) =>
				s.id === event.website_source_id ? { ...s, status: WebsiteSourceStatus.FAILED, error_message: event.error } : s
			);
			// Clean up progress
			const { [event.website_source_id]: _, ...rest } = crawlProgress;
			crawlProgress = rest;
			toast.error(m.toasts_websitecrawlfailed());
		});

		// Reconnect handler
		const unsubReconnect = liveWebSocket.on('reconnected', () => {
			loadDocuments(true);
			loadWebsiteSources(true);
		});

		// Initial load of websites (if not preloaded by page load)
		if (!data.websiteSources) loadWebsiteSources();

		return () => {
			unsubReady();
			unsubFailed();
			unsubCrawlStarted();
			unsubCrawlProgress();
			unsubCrawlComplete();
			unsubCrawlFailed();
			unsubReconnect();
		};
	});
</script>

<div class="space-y-8">
	<div>
		<h1 class="text-3xl font-bold tracking-tight text-balance">{m.knowledge_title()}</h1>
		<p class="text-muted-foreground text-pretty">{m.knowledge_description()}</p>
	</div>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	<!-- Tab Navigation -->
	<TabNavigation
		tabs={[
			{ id: 'documents', label: m.knowledge_documentstab(), icon: FileText },
			{ id: 'websites', label: m.knowledge_websitestab(), icon: Globe }
		]}
		{activeTab}
		onTabChange={(tab) => switchTab(tab as Tab)}
	/>

	<!-- ============================================ -->
	<!-- Documents Tab -->
	<!-- ============================================ -->
	{#if activeTab === 'documents'}
		<Card>
			<CardHeader>
				<CardTitle>{m.knowledge_documentstitle()}</CardTitle>
				<CardDescription>{m.knowledge_documentsdescription()}</CardDescription>
			</CardHeader>
			<CardContent>
				<!-- Upload Zone -->
				<!-- svelte-ignore a11y_no_static_element_interactions -->
				<div
					class="relative mb-6 cursor-pointer rounded-lg border-2 border-dashed p-12 text-center transition-colors {dragOver
						? 'border-primary bg-primary/5'
						: 'border-muted-foreground/25 hover:border-muted-foreground/50'}"
					ondrop={handleDrop}
					ondragover={handleDragOver}
					ondragleave={handleDragLeave}
				>
					{#if isUploading}
						<div class="flex flex-col items-center gap-2">
							<Spinner size="lg" />
							<p class="text-muted-foreground">{m.knowledge_uploading()}</p>
						</div>
					{:else}
						<input
							type="file"
							accept=".pdf,.docx,.txt,.md"
							multiple
							onchange={(e) => handleFileUpload(e.currentTarget.files)}
							class="absolute inset-0 cursor-pointer opacity-0"
							aria-label={m.knowledge_dropfileshere()}
						/>
						<div class="flex flex-col items-center gap-4">
							<div class="bg-muted text-muted-foreground flex h-16 w-16 items-center justify-center rounded-lg">
								<Upload class="h-8 w-8" />
							</div>
							<div class="space-y-2">
								<p class="text-foreground font-medium">{m.knowledge_dropfileshere()}</p>
								<p class="text-muted-foreground text-sm">{m.knowledge_orclicktobrowse()}</p>
								<p class="text-muted-foreground text-xs">{m.knowledge_supportedformats()}</p>
							</div>
						</div>
					{/if}
				</div>

				<!-- Documents List -->
				{#if isLoading && knowledgeDocs.length === 0}
					<div class="flex items-center justify-center py-8">
						<Spinner size="lg" />
					</div>
				{:else if knowledgeDocs.length === 0}
					<div class="py-8 text-center">
						<div class="bg-primary/15 mx-auto mb-6 flex h-20 w-20 items-center justify-center rounded-2xl">
							<BookOpen class="text-primary h-10 w-10" strokeWidth={1.5} />
						</div>
						<h3 class="text-foreground text-xl font-semibold">{m.knowledge_nodocuments()}</h3>
						<p class="text-muted-foreground mt-2">{m.knowledge_nodocumentshint()}</p>
					</div>
				{:else}
					<!-- Mobile sort selector -->
					<MobileSortSelector
						options={[
							{ column: 'created', direction: 'desc', label: `${m.knowledge_columndate()} ↓` },
							{ column: 'created', direction: 'asc', label: `${m.knowledge_columndate()} ↑` },
							{ column: 'name', direction: 'asc', label: `${m.knowledge_columnname()} ↑` },
							{ column: 'name', direction: 'desc', label: `${m.knowledge_columnname()} ↓` },
							{ column: 'size', direction: 'asc', label: `${m.knowledge_columnsize()} ↑` },
							{ column: 'size', direction: 'desc', label: `${m.knowledge_columnsize()} ↓` },
							{
								column: 'status',
								direction: 'asc',
								label: `${m.knowledge_columnstatus()} ↑`
							},
							{
								column: 'status',
								direction: 'desc',
								label: `${m.knowledge_columnstatus()} ↓`
							}
						]}
						sortColumn={docSortColumn}
						sortDirection={docSortDirection}
						onSortChange={(col, dir) => {
							docSortColumn = col as DocSortColumn;
							docSortDirection = dir;
						}}
					/>

					<!-- Mobile card view -->
					<div class="space-y-3 md:hidden">
						{#each sortedDocs as doc (doc.id)}
							<Card>
								<CardContent class="p-4">
									<div class="flex items-start justify-between">
										<div class="flex items-center gap-2">
											<FileText class="text-muted-foreground h-5 w-5" />
											<span class="font-medium">{doc.original_filename}</span>
										</div>
										<div class="flex items-center">
											<Button
												variant="ghost"
												size="icon"
												onclick={() => handleDownloadDocument(doc)}
												aria-label={m.knowledge_download()}
											>
												<Download class="h-4 w-4" />
											</Button>
											<Button
												variant="ghost"
												size="icon"
												onclick={() => (showDeleteDocConfirm = doc.id)}
												aria-label={m.common_delete()}
											>
												<Trash2 class="h-4 w-4" />
											</Button>
										</div>
									</div>
									<div class="text-muted-foreground mt-2 flex flex-wrap items-center gap-3 text-sm">
										<span>{formatFileSize(doc.file_size)}</span>
										<span>•</span>
										{#if doc.status === KnowledgeDocumentStatus.READY}
											<Badge variant="success">{m.knowledge_statusready()}</Badge>
										{:else if doc.status === KnowledgeDocumentStatus.PROCESSING}
											<Badge variant="warning">{m.knowledge_statusprocessing()}</Badge>
										{:else}
											<Badge variant="destructive">{m.knowledge_statusfailed()}</Badge>
										{/if}
									</div>
									<div class="text-muted-foreground mt-2 text-xs">
										{formatDate(doc.created_at)}
									</div>
								</CardContent>
							</Card>
						{/each}
					</div>

					<!-- Desktop table view -->
					<div class="hidden md:block">
						<Table>
							<TableHeader>
								<TableRow>
									<SortableTableHead
										column="name"
										label={m.knowledge_columnname()}
										sortColumn={docSortColumn}
										sortDirection={docSortDirection}
										ontoggle={handleDocSort}
									/>
									<SortableTableHead
										column="size"
										label={m.knowledge_columnsize()}
										sortColumn={docSortColumn}
										sortDirection={docSortDirection}
										ontoggle={handleDocSort}
									/>
									<SortableTableHead
										column="status"
										label={m.knowledge_columnstatus()}
										sortColumn={docSortColumn}
										sortDirection={docSortDirection}
										ontoggle={handleDocSort}
									/>
									<SortableTableHead
										column="created"
										label={m.knowledge_columndate()}
										sortColumn={docSortColumn}
										sortDirection={docSortDirection}
										ontoggle={handleDocSort}
									/>
									<TableHead class="w-24">{m.common_actions()}</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{#each sortedDocs as doc (doc.id)}
									<TableRow>
										<TableCell class="font-medium">
											<div class="flex items-center gap-2">
												<FileText class="text-muted-foreground h-4 w-4" />
												{doc.original_filename}
											</div>
										</TableCell>
										<TableCell>{formatFileSize(doc.file_size)}</TableCell>
										<TableCell>
											{#if doc.status === KnowledgeDocumentStatus.READY}
												<Badge variant="success">{m.knowledge_statusready()}</Badge>
											{:else if doc.status === KnowledgeDocumentStatus.PROCESSING}
												<Badge variant="warning">{m.knowledge_statusprocessing()}</Badge>
											{:else}
												<Badge variant="destructive">{m.knowledge_statusfailed()}</Badge>
											{/if}
										</TableCell>
										<TableCell>{formatDate(doc.created_at)}</TableCell>
										<TableCell>
											<div class="flex items-center">
												<Button
													variant="ghost"
													size="icon"
													onclick={() => handleDownloadDocument(doc)}
													aria-label={m.knowledge_download()}
													class="h-9 w-9 shrink-0 p-0"
												>
													<Download class="h-4 w-4" />
												</Button>
												<Button
													variant="ghost"
													size="icon"
													onclick={() => (showDeleteDocConfirm = doc.id)}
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
	{/if}

	<!-- ============================================ -->
	<!-- Websites Tab -->
	<!-- ============================================ -->
	{#if activeTab === 'websites'}
		<Card>
			<CardHeader>
				<div class="flex items-center justify-between">
					<div class="space-y-1.5">
						<CardTitle>{m.knowledge_websitestab()}</CardTitle>
						<CardDescription>{m.knowledge_websitesdescription()}</CardDescription>
					</div>
					<Button onclick={() => (showAddWebsite = true)}>
						<Plus class="mr-2 h-4 w-4" />
						{m.knowledge_addwebsite()}
					</Button>
				</div>
			</CardHeader>
			<CardContent>
				{#if isLoadingWebsites && websiteSources.length === 0}
					<div class="flex items-center justify-center py-8">
						<Spinner size="lg" />
					</div>
				{:else if websiteSources.length === 0}
					<div class="py-8 text-center">
						<div class="bg-primary/15 mx-auto mb-6 flex h-20 w-20 items-center justify-center rounded-2xl">
							<Globe class="text-primary h-10 w-10" strokeWidth={1.5} />
						</div>
						<h3 class="text-foreground text-xl font-semibold">{m.knowledge_nowebsites()}</h3>
						<p class="text-muted-foreground mt-2">{m.knowledge_nowebsiteshint()}</p>
					</div>
				{:else}
					<!-- Mobile sort selector -->
					<MobileSortSelector
						options={[
							{
								column: 'crawled',
								direction: 'desc',
								label: `${m.knowledge_websitecolumncrawled()} ↓`
							},
							{
								column: 'crawled',
								direction: 'asc',
								label: `${m.knowledge_websitecolumncrawled()} ↑`
							},
							{
								column: 'name',
								direction: 'asc',
								label: `${m.knowledge_websitecolumnname()} ↑`
							},
							{
								column: 'name',
								direction: 'desc',
								label: `${m.knowledge_websitecolumnname()} ↓`
							},
							{
								column: 'pages',
								direction: 'desc',
								label: `${m.knowledge_websitecolumnpages()} ↓`
							},
							{
								column: 'pages',
								direction: 'asc',
								label: `${m.knowledge_websitecolumnpages()} ↑`
							}
						]}
						sortColumn={webSortColumn}
						sortDirection={webSortDirection}
						onSortChange={(col, dir) => {
							webSortColumn = col as WebsiteSortColumn;
							webSortDirection = dir;
						}}
					/>

					<!-- Mobile card view -->
					<div class="space-y-3 md:hidden">
						{#each sortedWebsites as source (source.id)}
							<Card>
								<CardContent class="p-4">
									<div class="flex items-start justify-between">
										<div class="min-w-0 flex-1">
											<div class="flex items-center gap-2">
												<Globe class="text-muted-foreground h-5 w-5 shrink-0" />
												<span class="truncate font-medium">{source.name}</span>
											</div>
											<p class="text-muted-foreground mt-1 truncate text-xs">
												{source.url}
											</p>
										</div>
									</div>
									<div class="text-muted-foreground mt-3 flex flex-wrap items-center gap-3 text-sm">
										{#if source.status === WebsiteSourceStatus.CRAWLING}
											<Badge variant="warning">
												<Spinner size="sm" class="mr-1" />
												{m.knowledge_websitestatuscrawling()}
											</Badge>
											{#if crawlProgress[source.id]}
												<span class="text-xs">
													{m.knowledge_websitecrawling({
														pages_crawled: crawlProgress[source.id].pages_crawled,
														max_pages: crawlProgress[source.id].max_pages
													})}
												</span>
											{/if}
										{:else if source.status === WebsiteSourceStatus.FAILED}
											<Badge variant="destructive">{m.knowledge_websitestatusfailed()}</Badge>
										{:else}
											<Badge variant="success">{m.knowledge_websitestatusidle()}</Badge>
										{/if}
										<span>•</span>
										<span
											>{m.knowledge_websitepages({
												count: source.page_count
											})}</span
										>
									</div>
									{#if source.last_crawled_at}
										<div class="text-muted-foreground mt-2 text-xs">
											{formatDate(source.last_crawled_at)}
										</div>
									{/if}
									<div class="mt-3 flex gap-2">
										<Button
											variant="outline"
											size="sm"
											onclick={() => goto(`/dashboard/knowledge/websites/${source.id}`)}
										>
											{m.knowledge_websiteviewpages()}
											<ChevronRight class="ml-1 h-3 w-3" />
										</Button>
										<Button
											variant="outline"
											size="sm"
											onclick={() => handleRecrawl(source.id)}
											disabled={source.status === WebsiteSourceStatus.CRAWLING}
										>
											<RotateCcw class="mr-1 h-3 w-3" />
											{m.knowledge_websiterecrawl()}
										</Button>
										<Button
											variant="ghost"
											size="icon"
											onclick={() => (showDeleteWebsiteConfirm = source.id)}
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
					<div class="hidden md:block">
						<Table>
							<TableHeader>
								<TableRow>
									<SortableTableHead
										column="name"
										label={m.knowledge_websitecolumnname()}
										sortColumn={webSortColumn}
										sortDirection={webSortDirection}
										ontoggle={handleWebSort}
									/>
									<SortableTableHead
										column="status"
										label={m.knowledge_websitecolumnstatus()}
										sortColumn={webSortColumn}
										sortDirection={webSortDirection}
										ontoggle={handleWebSort}
									/>
									<SortableTableHead
										column="pages"
										label={m.knowledge_websitecolumnpages()}
										sortColumn={webSortColumn}
										sortDirection={webSortDirection}
										ontoggle={handleWebSort}
									/>
									<SortableTableHead
										column="crawled"
										label={m.knowledge_websitecolumncrawled()}
										sortColumn={webSortColumn}
										sortDirection={webSortDirection}
										ontoggle={handleWebSort}
									/>
									<TableHead class="w-36">{m.common_actions()}</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{#each sortedWebsites as source (source.id)}
									<TableRow class="cursor-pointer" onclick={() => goto(`/dashboard/knowledge/websites/${source.id}`)}>
										<TableCell class="font-medium">
											<div class="flex items-center gap-2">
												<Globe class="text-muted-foreground h-4 w-4 shrink-0" />
												<div class="min-w-0">
													<span class="block truncate">{source.name}</span>
													<span class="text-muted-foreground block truncate text-xs">{source.url}</span>
												</div>
											</div>
										</TableCell>
										<TableCell>
											{#if source.status === WebsiteSourceStatus.CRAWLING}
												<Badge variant="warning">
													<Spinner size="sm" class="mr-1" />
													{m.knowledge_websitestatuscrawling()}
												</Badge>
												{#if crawlProgress[source.id]}
													<span class="text-muted-foreground mt-1 block text-xs">
														{crawlProgress[source.id].pages_crawled} / {crawlProgress[source.id].max_pages}
													</span>
												{/if}
											{:else if source.status === WebsiteSourceStatus.FAILED}
												<Badge variant="destructive">{m.knowledge_websitestatusfailed()}</Badge>
											{:else}
												<Badge variant="success">{m.knowledge_websitestatusidle()}</Badge>
											{/if}
										</TableCell>
										<TableCell>{source.page_count}</TableCell>
										<TableCell>
											{#if source.last_crawled_at}
												{formatDate(source.last_crawled_at)}
											{:else}
												—
											{/if}
										</TableCell>
										<TableCell>
											<!-- svelte-ignore a11y_click_events_have_key_events -->
											<!-- svelte-ignore a11y_no_static_element_interactions -->
											<div class="flex items-center" onclick={(e) => e.stopPropagation()}>
												<Button
													variant="ghost"
													size="icon"
													onclick={() => handleRecrawl(source.id)}
													disabled={source.status === WebsiteSourceStatus.CRAWLING}
													aria-label={m.knowledge_websiterecrawl()}
													class="h-9 w-9 shrink-0 p-0"
												>
													<RotateCcw class="h-4 w-4" />
												</Button>
												<Button
													variant="ghost"
													size="icon"
													onclick={() => (showDeleteWebsiteConfirm = source.id)}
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

					<div class="mt-4">
						<Pagination
							currentPage={websitesCurrentPage}
							totalPages={websitesTotalPages}
							totalItems={websitesTotal}
							pageSize={websitesPageSize}
							isLoading={isLoadingWebsites}
							onchange={goToWebsitesPage}
						/>
					</div>
				{/if}
			</CardContent>
		</Card>
	{/if}
</div>

<!-- ============================================ -->
<!-- Delete Document Confirm Modal -->
<!-- ============================================ -->
<Dialog
	open={showDeleteDocConfirm !== null}
	title={m.knowledge_deletedocumenttitle()}
	onOpenChange={(open) => {
		if (!open) showDeleteDocConfirm = null;
	}}
>
	<p class="text-muted-foreground mb-6">{m.knowledge_deletedocumentconfirm()}</p>
	<div class="flex justify-end gap-3">
		<Button variant="outline" onclick={() => (showDeleteDocConfirm = null)}>
			{m.common_cancel()}
		</Button>
		<Button
			variant="destructive"
			onclick={() => showDeleteDocConfirm && handleDeleteDocument(showDeleteDocConfirm)}
			disabled={isDeletingDocument !== null}
		>
			{#if isDeletingDocument}
				<Spinner size="sm" class="mr-2" />
			{/if}
			{m.common_confirm()}
		</Button>
	</div>
</Dialog>

<!-- ============================================ -->
<!-- Delete Website Confirm Modal -->
<!-- ============================================ -->
<Dialog
	open={showDeleteWebsiteConfirm !== null}
	title={m.knowledge_websitedeletetitle()}
	onOpenChange={(open) => {
		if (!open) showDeleteWebsiteConfirm = null;
	}}
>
	<p class="text-muted-foreground mb-6">{m.knowledge_websitedeleteconfirm()}</p>
	<div class="flex justify-end gap-3">
		<Button variant="outline" onclick={() => (showDeleteWebsiteConfirm = null)}>
			{m.common_cancel()}
		</Button>
		<Button
			variant="destructive"
			onclick={() => showDeleteWebsiteConfirm && handleDeleteWebsite(showDeleteWebsiteConfirm)}
			disabled={isDeletingWebsite !== null}
		>
			{#if isDeletingWebsite}
				<Spinner size="sm" class="mr-2" />
			{/if}
			{m.common_confirm()}
		</Button>
	</div>
</Dialog>

<!-- ============================================ -->
<!-- Add Website Dialog -->
<!-- ============================================ -->
<Dialog
	open={showAddWebsite}
	title={m.knowledge_addwebsitetitle()}
	description={m.knowledge_addwebsitedesc()}
	onOpenChange={(open) => {
		if (!open) {
			showAddWebsite = false;
			resetAddWebsiteForm();
		}
	}}
	class="max-w-lg"
>
	<form
		onsubmit={(e) => {
			e.preventDefault();
			handleCreateWebsite();
		}}
		class="space-y-4"
	>
		<!-- URL input -->
		<div>
			<label for="website-url" class="mb-1.5 block text-sm font-medium">
				{m.knowledge_websiteurl()}
			</label>
			<Input
				id="website-url"
				type="url"
				bind:value={newWebsiteUrl}
				placeholder={m.knowledge_websiteurlplaceholder()}
				required
			/>
		</div>

		<!-- Name input (optional) -->
		<div>
			<label for="website-name" class="mb-1.5 block text-sm font-medium">
				{m.knowledge_websitename()}
				<span class="text-muted-foreground font-normal">({m.common_optional()})</span>
			</label>
			<Input id="website-name" bind:value={newWebsiteName} placeholder={m.knowledge_websitenameplaceholder()} />
		</div>

		<!-- Advanced options toggle -->
		<button
			type="button"
			class="text-muted-foreground hover:text-foreground flex items-center gap-1 text-sm transition-colors"
			onclick={() => (showAdvancedOptions = !showAdvancedOptions)}
		>
			<ChevronRight class="h-4 w-4 transition-transform {showAdvancedOptions ? 'rotate-90' : ''}" />
			{m.knowledge_websiteoptions()}
		</button>

		{#if showAdvancedOptions}
			<div class="space-y-5 rounded-lg border p-4">
				<!-- Max depth slider -->
				<div>
					<div class="mb-2 flex items-center justify-between">
						<label for="max-depth" class="text-sm font-medium">
							{m.knowledge_websitemaxdepth()}
						</label>
						<span class="text-muted-foreground text-sm">{newMaxDepth}</span>
					</div>
					<Slider id="max-depth" bind:value={newMaxDepth} min={1} max={5} step={1} />
				</div>

				<!-- Max pages slider -->
				<div>
					<div class="mb-2 flex items-center justify-between">
						<label for="max-pages" class="text-sm font-medium">
							{m.knowledge_websitemaxpages()}
						</label>
						<span class="text-muted-foreground text-sm">{newMaxPages}</span>
					</div>
					<Slider id="max-pages" bind:value={newMaxPages} min={10} max={300} step={10} />
				</div>

				<!-- Auto-update toggle -->
				<div class="flex items-center justify-between">
					<label for="auto-update" class="text-sm font-medium">
						{m.knowledge_websiteautoupdate()}
					</label>
					<Switch id="auto-update" bind:checked={newAutoUpdate} />
				</div>

				<!-- Update frequency (visible only when auto-update is on) -->
				{#if newAutoUpdate}
					<div>
						<label for="update-frequency" class="mb-1.5 block text-sm font-medium">
							{m.knowledge_websiteupdatefrequency()}
						</label>
						<Select
							id="update-frequency"
							bind:value={newUpdateFrequency}
							options={[
								{
									value: 'daily',
									label: m.knowledge_websitefrequencydaily()
								},
								{
									value: 'weekly',
									label: m.knowledge_websitefrequencyweekly()
								},
								{
									value: 'monthly',
									label: m.knowledge_websitefrequencymonthly()
								}
							]}
						/>
					</div>
				{/if}
			</div>
		{/if}

		<!-- Submit -->
		<div class="flex justify-end gap-3 pt-2">
			<Button
				type="button"
				variant="outline"
				onclick={() => {
					showAddWebsite = false;
					resetAddWebsiteForm();
				}}
			>
				{m.common_cancel()}
			</Button>
			<Button type="submit" disabled={!newWebsiteUrl.trim() || isCreatingWebsite}>
				{#if isCreatingWebsite}
					<Spinner size="sm" class="mr-2" />
				{/if}
				{m.knowledge_addwebsite()}
			</Button>
		</div>
	</form>
</Dialog>
