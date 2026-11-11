<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { McpAuthType, McpTransport } from '#lib/constants.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import {
		createMcpConnection,
		deleteMcpConnection,
		listMcpConnections,
		updateMcpConnection
	} from '#lib/api/generated/index.js';
	import type {
		McpAuthTypeEnum,
		McpConnectionResponse as McpConnection,
		McpTransportEnum
	} from '#lib/api/generated/index.js';
	import { untrack } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import {
		SortableTableHead,
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow
	} from '#lib/components/ui/table/index.js';
	import { SkeletonTable } from '#lib/components/ui/skeleton/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { MobileSortSelector } from '#lib/components/ui/mobile-sort-selector/index.js';
	import { RowActions } from '#lib/components/ui/row-actions/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { applySortDirection, getErrorMessage, toggleSort, type SortDirection } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Server, Pencil, Trash2 } from '@lucide/svelte';

	interface Props {
		showAddDialog?: boolean;
		initialConnections?: McpConnection[];
	}

	let { showAddDialog = $bindable(false), initialConnections }: Props = $props();

	let connections = $state<McpConnection[]>([]);

	$effect.pre(() => {
		if (initialConnections) connections = initialConnections;
	});

	type ServerSortColumn = 'name' | 'url' | 'transport';
	let serverSortColumn = $state<ServerSortColumn>('name');
	let serverSortDirection = $state<SortDirection>('asc');

	function handleServerSort(column: ServerSortColumn) {
		const result = toggleSort(serverSortColumn, serverSortDirection, column);
		serverSortColumn = result.column;
		serverSortDirection = result.direction;
	}

	const sortedConnections = $derived.by(() => {
		return [...connections].sort((a, b) => {
			let comparison = 0;
			switch (serverSortColumn) {
				case 'name':
					comparison = a.display_name.localeCompare(b.display_name);
					break;
				case 'url':
					comparison = a.server_url.localeCompare(b.server_url);
					break;
				case 'transport':
					comparison = a.transport.localeCompare(b.transport);
					break;
			}
			return applySortDirection(comparison, serverSortDirection);
		});
	});

	const connectionsLoad = createResource(
		async () => {
			const response = await listMcpConnections({ throwOnError: true });
			connections = response.items;
		},
		{ immediate: untrack(() => initialConnections === undefined), onError: () => m.mcpservers_loaderror(), toast: true }
	);

	const transportOptions = $derived([
		{ value: 'streamable_http', label: m.mcpservers_transport_streamable_http() },
		{ value: 'sse', label: m.mcpservers_transport_sse() }
	]);

	function transportLabel(t: McpTransportEnum): string {
		return t === McpTransport.SSE ? m.mcpservers_transport_sse() : m.mcpservers_transport_streamable_http();
	}

	const authOptions = $derived([
		{ value: 'bearer', label: m.mcpservers_auth_bearer() },
		{ value: 'custom_headers', label: m.mcpservers_auth_headers() },
		{ value: 'none', label: m.mcpservers_auth_none() }
	]);

	let addDialogOpen = $state(false);
	let editingConnection = $state<McpConnection | null>(null);
	let displayName = $state('');
	let serverUrl = $state('');
	let transport = $state<McpTransportEnum>('streamable_http');
	let authType = $state<McpAuthTypeEnum>('bearer');
	let bearerToken = $state('');
	let headerRows = $state<{ name: string; value: string }[]>([{ name: '', value: '' }]);
	let saveError = $state('');

	let filledHeaderRows = $derived(headerRows.filter((r) => r.name.trim() && r.value.trim()));
	let headerRowsValid = $derived(
		filledHeaderRows.length > 0 && headerRows.every((r) => (r.name.trim() ? r.value.trim() : !r.value.trim()))
	);
	let credentialReady = $derived(
		editingConnection !== null ||
			authType === McpAuthType.NONE ||
			(authType === McpAuthType.BEARER ? !!bearerToken : headerRowsValid)
	);

	function openEditDialog(connection: McpConnection) {
		editingConnection = connection;
		displayName = connection.display_name;
		serverUrl = connection.server_url;
		transport = connection.transport;
		authType = connection.auth_type;
		bearerToken = '';
		headerRows = [{ name: '', value: '' }];
		saveError = '';
		addDialogOpen = true;
	}

	function openAddDialog() {
		editingConnection = null;
		displayName = '';
		serverUrl = '';
		transport = 'streamable_http';
		authType = 'bearer';
		bearerToken = '';
		headerRows = [{ name: '', value: '' }];
		saveError = '';
		addDialogOpen = true;
	}

	$effect(() => {
		if (showAddDialog) openAddDialog();
	});

	function setDialogOpen(open: boolean) {
		addDialogOpen = open;
		if (!open) showAddDialog = false;
	}

	function friendlyCreateError(err: unknown): string {
		const raw = getErrorMessage(err, '');
		if (raw.includes('url_not_allowed')) return m.mcpservers_error_urlnotallowed();
		if (raw.includes('already_exists')) return m.mcpservers_error_duplicate();
		if (raw.includes('connect_failed')) return m.mcpservers_error_connect();
		return m.mcpservers_saveerror();
	}

	const addAction = createResource(
		async () => {
			const credentials = {
				bearer_token: authType === McpAuthType.BEARER && bearerToken ? bearerToken : null,
				headers:
					authType === McpAuthType.CUSTOM_HEADERS && filledHeaderRows.length > 0
						? Object.fromEntries(filledHeaderRows.map((r) => [r.name.trim(), r.value.trim()]))
						: null
			};
			if (editingConnection) {
				const updated = await updateMcpConnection({
					path: { connection_id: editingConnection.id },
					body: {
						display_name: displayName.trim(),
						server_url: serverUrl.trim(),
						transport,
						auth_type: authType,
						...credentials
					},
					throwOnError: true
				});
				connections = connections.map((c) => (c.id === updated.id ? updated : c));
				setDialogOpen(false);
				toast.success(m.mcpservers_updated());
				return;
			}
			const created = await createMcpConnection({
				body: {
					display_name: displayName.trim(),
					server_url: serverUrl.trim(),
					transport,
					auth_type: authType,
					bearer_token: authType === McpAuthType.BEARER ? bearerToken : null,
					headers:
						authType === McpAuthType.CUSTOM_HEADERS
							? Object.fromEntries(filledHeaderRows.map((r) => [r.name.trim(), r.value.trim()]))
							: null
				},
				throwOnError: true
			});
			connections = [...connections, created];
			setDialogOpen(false);
			toast.success(m.mcpservers_created());
		},
		{ onError: (err) => friendlyCreateError(err) }
	);

	$effect(() => {
		if (addAction.error) saveError = addAction.error;
	});

	let deleteTarget = $state<McpConnection | null>(null);
	let deleteDialogOpen = $state(false);

	function openDeleteDialog(connection: McpConnection) {
		deleteTarget = connection;
		deleteDialogOpen = true;
	}

	const deleteAction = createResource(
		async () => {
			if (!deleteTarget) return;
			await deleteMcpConnection({ path: { connection_id: deleteTarget.id }, throwOnError: true });
			connections = connections.filter((c) => c.id !== deleteTarget!.id);
			deleteDialogOpen = false;
			deleteTarget = null;
		},
		{ onError: (err) => getErrorMessage(err, m.mcpservers_deleteerror()), toast: true }
	);
</script>

{#snippet rowActions(connection: McpConnection)}
	<RowActions
		actions={[
			{ label: m.common_edit(), icon: Pencil, onclick: () => openEditDialog(connection) },
			{
				label: m.mcpservers_delete(),
				icon: Trash2,
				kind: 'destructive',
				onclick: () => openDeleteDialog(connection)
			}
		]}
	/>
{/snippet}

<Card>
	<CardHeader>
		<CardTitle>{m.mcpservers_title()}</CardTitle>
		<CardDescription>{m.mcpservers_desc()}</CardDescription>
	</CardHeader>
	{#if connectionsLoad.isLoading}
		<CardContent>
			<SkeletonTable columns={4} />
		</CardContent>
	{:else if connectionsLoad.error}
		<CardContent>
			<LoadError onRetry={() => connectionsLoad.run()} />
		</CardContent>
	{:else if connections.length === 0}
		<CardContent>
			<SectionEmpty icon={Server} title={m.mcpservers_empty()} description={m.mcpservers_emptydesc()} />
		</CardContent>
	{:else}
		<CardContent class="space-y-3 md:hidden">
			{#if connections.length > 1}
				<MobileSortSelector
					options={[
						{ column: 'name', direction: 'asc', label: m.mcpservers_table_name() + ' ↑' },
						{ column: 'name', direction: 'desc', label: m.mcpservers_table_name() + ' ↓' },
						{ column: 'url', direction: 'asc', label: m.mcpservers_table_url() + ' ↑' },
						{ column: 'url', direction: 'desc', label: m.mcpservers_table_url() + ' ↓' },
						{ column: 'transport', direction: 'asc', label: m.mcpservers_table_transport() + ' ↑' },
						{ column: 'transport', direction: 'desc', label: m.mcpservers_table_transport() + ' ↓' }
					]}
					sortColumn={serverSortColumn}
					sortDirection={serverSortDirection}
					onSortChange={(column, direction) => {
						serverSortColumn = column as ServerSortColumn;
						serverSortDirection = direction;
					}}
				/>
			{/if}
			{#each sortedConnections as connection (connection.id)}
				<div class="border-border space-y-2 border-t pt-3">
					<div class="flex items-start justify-between gap-2">
						<div class="min-w-0">
							<p class="font-medium wrap-anywhere">{connection.display_name}</p>
							<p class="text-muted-foreground text-xs">{transportLabel(connection.transport)}</p>
						</div>
						{@render rowActions(connection)}
					</div>
					<code class="text-muted-foreground block font-mono text-xs wrap-anywhere">{connection.server_url}</code>
				</div>
			{/each}
		</CardContent>
		<div class="hidden md:block">
			<Table>
				<TableHeader>
					<TableRow>
						<SortableTableHead
							column="name"
							label={m.mcpservers_table_name()}
							sortColumn={serverSortColumn}
							sortDirection={serverSortDirection}
							ontoggle={handleServerSort}
						/>
						<SortableTableHead
							column="url"
							label={m.mcpservers_table_url()}
							sortColumn={serverSortColumn}
							sortDirection={serverSortDirection}
							ontoggle={handleServerSort}
						/>
						<SortableTableHead
							column="transport"
							label={m.mcpservers_table_transport()}
							sortColumn={serverSortColumn}
							sortDirection={serverSortDirection}
							ontoggle={handleServerSort}
						/>
						<TableHead class="text-right">{m.common_actions()}</TableHead>
					</TableRow>
				</TableHeader>
				<TableBody>
					{#each sortedConnections as connection (connection.id)}
						<TableRow>
							<TableCell class="font-medium">{connection.display_name}</TableCell>
							<TableCell>
								<code class="bg-muted rounded-sm px-2 py-1 font-mono text-xs break-all">{connection.server_url}</code>
							</TableCell>
							<TableCell>{transportLabel(connection.transport)}</TableCell>
							<TableCell class="text-right">
								{@render rowActions(connection)}
							</TableCell>
						</TableRow>
					{/each}
				</TableBody>
			</Table>
		</div>
	{/if}
</Card>

<Dialog
	bind:open={() => addDialogOpen, setDialogOpen}
	title={editingConnection ? m.mcpservers_edittitle() : m.mcpservers_add()}
	description={editingConnection ? m.mcpservers_tokenkeephint() : m.mcpservers_desc()}
>
	<form
		onsubmit={(e) => {
			e.preventDefault();
			saveError = '';
			addAction.run();
		}}
		class="space-y-4"
	>
		{#if saveError}
			<Alert variant="error">{saveError}</Alert>
		{/if}

		<Field label={m.mcpservers_displayname()} required>
			{#snippet control(props)}
				<Input
					{...props}
					bind:value={displayName}
					placeholder={m.mcpservers_displaynameplaceholder()}
					autocomplete="off"
					enterkeyhint="next"
					disabled={addAction.isLoading}
				/>
			{/snippet}
		</Field>

		<Field label={m.mcpservers_url()} required hint={m.mcpservers_urlhelp()}>
			{#snippet control(props)}
				<Input
					{...props}
					type="url"
					bind:value={serverUrl}
					placeholder={m.mcpservers_urlplaceholder()}
					autocomplete="off"
					spellcheck={false}
					enterkeyhint="next"
					disabled={addAction.isLoading}
				/>
			{/snippet}
		</Field>

		<Field label={m.mcpservers_transport()}>
			{#snippet control(props)}
				<Select
					{...props}
					value={transport}
					options={transportOptions}
					disabled={addAction.isLoading}
					onchange={(v) => (transport = v as McpTransportEnum)}
				/>
			{/snippet}
		</Field>

		<Field label={m.mcpservers_auth()} hint={m.mcpservers_authhelp()}>
			{#snippet control(props)}
				<Select
					{...props}
					value={authType}
					options={authOptions}
					disabled={addAction.isLoading}
					onchange={(v) => (authType = v as McpAuthTypeEnum)}
				/>
			{/snippet}
		</Field>

		{#if authType === McpAuthType.BEARER}
			<Field
				label={m.mcpservers_token()}
				required={editingConnection === null}
				hint={editingConnection ? m.mcpservers_tokenkeephint() : m.mcpservers_tokenhelp()}
			>
				{#snippet control(props)}
					<Input
						{...props}
						type="password"
						bind:value={bearerToken}
						autocomplete="off"
						spellcheck={false}
						enterkeyhint="done"
						disabled={addAction.isLoading}
					/>
				{/snippet}
			</Field>
		{:else if authType === McpAuthType.CUSTOM_HEADERS}
			<fieldset class="space-y-2">
				<legend class="text-sm font-medium">{m.mcpservers_headers()}</legend>
				<p class="text-muted-foreground text-sm">{m.mcpservers_headershelp()}</p>
				{#each headerRows as row, i (i)}
					<div class="flex gap-2">
						<Input
							bind:value={row.name}
							placeholder={m.mcpservers_headername()}
							aria-label={m.mcpservers_headername()}
							autocomplete="off"
							spellcheck={false}
							disabled={addAction.isLoading}
						/>
						<Input
							type="password"
							bind:value={row.value}
							placeholder={m.mcpservers_headervalue()}
							aria-label={m.mcpservers_headervalue()}
							autocomplete="off"
							spellcheck={false}
							disabled={addAction.isLoading}
						/>
						<Button
							type="button"
							variant="ghost"
							size="icon"
							aria-label={m.common_delete()}
							disabled={addAction.isLoading || headerRows.length === 1}
							onclick={() => (headerRows = headerRows.filter((_, idx) => idx !== i))}
						>
							<Trash2 class="size-4" />
						</Button>
					</div>
				{/each}
				<Button
					type="button"
					variant="outline"
					size="sm"
					disabled={addAction.isLoading || headerRows.length >= 8}
					onclick={() => (headerRows = [...headerRows, { name: '', value: '' }])}
				>
					{m.mcpservers_addheader()}
				</Button>
			</fieldset>
		{/if}

		<ActionGroup layout="stack" class="pt-2 sm:justify-end">
			<Button
				type="submit"
				loading={addAction.isLoading}
				disabled={!displayName.trim() || !serverUrl.trim() || !credentialReady}
			>
				{addAction.isLoading ? m.mcpservers_connecting() : editingConnection ? m.common_save() : m.mcpservers_connect()}
			</Button>
			<Button type="button" variant="outline" onclick={() => setDialogOpen(false)} disabled={addAction.isLoading}>
				{m.common_cancel()}
			</Button>
		</ActionGroup>
	</form>
</Dialog>

<ConfirmDialog
	bind:open={deleteDialogOpen}
	title={m.mcpservers_confirmdelete()}
	description={m.mcpservers_confirmdeletedesc()}
	cancelLabel={m.common_cancel()}
	confirmLabel={m.mcpservers_delete()}
	loading={deleteAction.isLoading}
	onConfirm={() => deleteAction.run()}
/>
