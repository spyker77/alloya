<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { onMount } from 'svelte';
	import { optimisticRemove } from '$lib/utils/optimistic';
	import {
		deleteDocument,
		downloadDocument as apiDownloadDocument,
		listDocuments,
		uploadDocument
	} from '$lib/api/generated';
	import type { KnowledgeDocumentResponse as KnowledgeDocument } from '$lib/api/generated';
	import { downloadBlob } from '$lib/utils';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { PageHeader } from '$lib/components/ui/page-header';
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
	import { createResource } from '$lib/utils/resource.svelte';
	import { Alert } from '$lib/components/ui/alert';
	import { Dialog } from '$lib/components/ui/dialog';
	import { MobileSortSelector } from '$lib/components/ui/mobile-sort-selector';
	import { FileDropZone } from '$lib/components/ui/file-drop-zone';
	import { BookOpen, FileText, Trash2, Download } from 'lucide-svelte';
	import { KnowledgeDocumentStatus } from '$lib/constants';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';

	let { data } = $props();

	// Mirror the backend upload limits — enforced inline so we fail before the round-trip.
	const MAX_UPLOAD_FILES = 20;
	const MAX_FILE_SIZE = 20 * 1024 * 1024; // Per-file cap well under Yandex's max — bounds vector-store cost/abuse.

	// svelte-ignore state_referenced_locally
	let knowledgeDocs = $state<KnowledgeDocument[]>(data.documents);
	let error = $state('');
	let isDeletingDocument = $state<string | null>(null);
	let showDeleteDocConfirm = $state<string | null>(null);
	let pendingFiles = $state<File[] | null>(null);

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

	const docsLoad = createResource(
		async () => {
			const response = await listDocuments({
				query: { page: 1, page_size: 50 },
				throwOnError: true
			});
			knowledgeDocs = response.items;
		},
		{ onError: () => m.errors_failedtoloaddata() }
	);

	$effect(() => {
		if (docsLoad.error) error = docsLoad.error;
	});

	function loadDocuments(silent = false) {
		void docsLoad.run({ silent });
	}

	const uploadAction = createResource(async () => {
		const files = pendingFiles;
		if (!files || files.length === 0) return;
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
	});

	function handleFileUpload(files: File[]) {
		pendingFiles = files;
		void uploadAction.run();
	}

	async function handleDeleteDocument(docId: string) {
		showDeleteDocConfirm = null;
		isDeletingDocument = docId;
		try {
			await optimisticRemove(
				() => knowledgeDocs,
				(next) => (knowledgeDocs = next),
				(d) => d.id === docId,
				() => deleteDocument({ path: { document_id: docId }, throwOnError: true })
			);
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

		// Reconnect handler
		const unsubReconnect = liveWebSocket.on('reconnected', () => {
			loadDocuments(true);
		});

		return () => {
			unsubReady();
			unsubFailed();
			unsubReconnect();
		};
	});
</script>

<DashboardPageMeta title={m.knowledge_title()} />

<div class="space-y-6">
	<PageHeader title={m.knowledge_title()} description={m.knowledge_description()} />

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	<Card>
		<CardHeader>
			<CardTitle>{m.knowledge_documentstitle()}</CardTitle>
			<CardDescription>{m.knowledge_documentsdescription()}</CardDescription>
		</CardHeader>
		<CardContent>
			<!-- Upload Zone -->
			<FileDropZone
				accept=".pdf,.docx,.xlsx,.txt,.md"
				multiple
				size="lg"
				label={m.knowledge_dropfileshere()}
				hint={m.knowledge_supportedformats()}
				rejectedText={m.common_unsupported_file_type()}
				maxFiles={MAX_UPLOAD_FILES}
				maxFilesText={m.common_max_files_exceeded({ max: MAX_UPLOAD_FILES })}
				maxSize={MAX_FILE_SIZE}
				maxSizeText={m.common_file_too_large({ maxMb: 20 })}
				loading={uploadAction.isLoading}
				loadingText={m.knowledge_uploading()}
				onupload={handleFileUpload}
				class="mb-6"
			/>

			<!-- Documents List -->
			{#if docsLoad.isLoading && knowledgeDocs.length === 0}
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
