<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { createMcpConnection, deleteMcpConnection, listMcpConnections } from '$lib/api/generated';
	import type { McpAuthTypeEnum, McpConnectionResponse as McpConnection, McpTransportEnum } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Select } from '$lib/components/ui/select';
	import { Field } from '$lib/components/ui/field';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '$lib/components/ui/table';
	import { Dialog } from '$lib/components/ui/dialog';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Alert } from '$lib/components/ui/alert';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { LoadError } from '$lib/components/ui/load-error';
	import { Plus, Server, Trash2 } from 'lucide-svelte';

	let connections = $state<McpConnection[]>([]);

	const connectionsLoad = createResource(
		async () => {
			const response = await listMcpConnections({ throwOnError: true });
			connections = response.items;
		},
		{ immediate: true, onError: () => m.mcpservers_loaderror() }
	);

	$effect(() => {
		if (connectionsLoad.error) toast.error(connectionsLoad.error);
	});

	const transportOptions = $derived([
		{ value: 'streamable_http', label: m.mcpservers_transport_streamable_http() },
		{ value: 'sse', label: m.mcpservers_transport_sse() }
	]);

	function transportLabel(t: McpTransportEnum): string {
		return t === 'sse' ? m.mcpservers_transport_sse() : m.mcpservers_transport_streamable_http();
	}

	const authOptions = $derived([
		{ value: 'bearer', label: m.mcpservers_auth_bearer() },
		{ value: 'custom_headers', label: m.mcpservers_auth_headers() },
		{ value: 'none', label: m.mcpservers_auth_none() }
	]);

	// Add dialog
	let addDialogOpen = $state(false);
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
	let credentialReady = $derived(authType === 'none' || (authType === 'bearer' ? !!bearerToken : headerRowsValid));

	function openAddDialog() {
		displayName = '';
		serverUrl = '';
		transport = 'streamable_http';
		authType = 'bearer';
		bearerToken = '';
		headerRows = [{ name: '', value: '' }];
		saveError = '';
		addDialogOpen = true;
	}

	// Backend details are machine codes (mcp_url_not_allowed:… / mcp_connect_failed:… / mcp_connection_already_exists).
	function friendlyCreateError(err: unknown): string {
		const raw = getErrorMessage(err, '');
		if (raw.includes('url_not_allowed')) return m.mcpservers_error_urlnotallowed();
		if (raw.includes('already_exists')) return m.mcpservers_error_duplicate();
		if (raw.includes('connect_failed')) return m.mcpservers_error_connect();
		return m.mcpservers_saveerror();
	}

	const addAction = createResource(
		async () => {
			const created = await createMcpConnection({
				body: {
					display_name: displayName.trim(),
					server_url: serverUrl.trim(),
					transport,
					auth_type: authType,
					bearer_token: authType === 'bearer' ? bearerToken : null,
					headers:
						authType === 'custom_headers'
							? Object.fromEntries(filledHeaderRows.map((r) => [r.name.trim(), r.value.trim()]))
							: null
				},
				throwOnError: true
			});
			connections = [...connections, created].sort((a, b) => a.display_name.localeCompare(b.display_name));
			addDialogOpen = false;
			toast.success(m.mcpservers_created());
		},
		{ onError: (err) => friendlyCreateError(err) }
	);

	$effect(() => {
		if (addAction.error) saveError = addAction.error;
	});

	// Delete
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
		{ onError: (err) => getErrorMessage(err, m.mcpservers_deleteerror()) }
	);

	$effect(() => {
		if (deleteAction.error) toast.error(deleteAction.error);
	});
</script>

<Card>
	<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
		<div class="space-y-1.5">
			<CardTitle>{m.mcpservers_title()}</CardTitle>
			<CardDescription>{m.mcpservers_desc()}</CardDescription>
		</div>
		<Button onclick={openAddDialog}>
			<Plus class="mr-2 h-4 w-4" />
			{m.mcpservers_add()}
		</Button>
	</CardHeader>
	<CardContent>
		{#if connectionsLoad.isLoading}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if connectionsLoad.error}
			<LoadError onRetry={() => connectionsLoad.run()} />
		{:else if connections.length === 0}
			<SectionEmpty icon={Server} title={m.mcpservers_empty()} description={m.mcpservers_emptydesc()} />
		{:else}
			<div class="overflow-x-auto">
				<Table>
					<TableHeader>
						<TableRow>
							<TableHead>{m.mcpservers_table_name()}</TableHead>
							<TableHead>{m.mcpservers_table_url()}</TableHead>
							<TableHead>{m.mcpservers_table_transport()}</TableHead>
							<TableHead class="text-right">{m.common_actions()}</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each connections as connection (connection.id)}
							<TableRow>
								<TableCell class="font-medium">{connection.display_name}</TableCell>
								<TableCell>
									<code class="bg-muted rounded-sm px-2 py-1 font-mono text-xs break-all">{connection.server_url}</code>
								</TableCell>
								<TableCell>{transportLabel(connection.transport)}</TableCell>
								<TableCell class="text-right">
									<Button
										variant="ghost"
										size="icon"
										class="text-muted-foreground hover:text-destructive"
										onclick={() => openDeleteDialog(connection)}
										aria-label={m.mcpservers_delete()}
									>
										<Trash2 class="h-4 w-4" />
									</Button>
								</TableCell>
							</TableRow>
						{/each}
					</TableBody>
				</Table>
			</div>
		{/if}
	</CardContent>
</Card>

<!-- Add MCP server dialog -->
<Dialog bind:open={addDialogOpen} title={m.mcpservers_add()} description={m.mcpservers_desc()}>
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

		{#if authType === 'bearer'}
			<Field label={m.mcpservers_token()} required hint={m.mcpservers_tokenhelp()}>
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
		{:else if authType === 'custom_headers'}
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

		<div class="flex justify-end gap-2 pt-2">
			<Button type="button" variant="outline" onclick={() => (addDialogOpen = false)} disabled={addAction.isLoading}>
				{m.common_cancel()}
			</Button>
			<Button
				type="submit"
				loading={addAction.isLoading}
				disabled={!displayName.trim() || !serverUrl.trim() || !credentialReady}
			>
				{addAction.isLoading ? m.mcpservers_connecting() : m.mcpservers_connect()}
			</Button>
		</div>
	</form>
</Dialog>

<!-- Delete confirm -->
<ConfirmDialog
	bind:open={deleteDialogOpen}
	title={m.mcpservers_confirmdelete()}
	description={m.mcpservers_confirmdeletedesc()}
	cancelLabel={m.common_cancel()}
	confirmLabel={m.mcpservers_delete()}
	loading={deleteAction.isLoading}
	onConfirm={() => deleteAction.run()}
/>
