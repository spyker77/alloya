<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { createMcpConnection, deleteMcpConnection, listMcpConnections } from '$lib/api/generated';
	import type { McpConnectionResponse as McpConnection, McpTransportEnum } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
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

	// Add dialog
	let addDialogOpen = $state(false);
	let displayName = $state('');
	let serverUrl = $state('');
	let transport = $state<McpTransportEnum>('streamable_http');
	let bearerToken = $state('');
	let saveError = $state('');

	function openAddDialog() {
		displayName = '';
		serverUrl = '';
		transport = 'streamable_http';
		bearerToken = '';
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
					bearer_token: bearerToken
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

		<div class="space-y-2">
			<Label for="mcp-display-name">{m.mcpservers_displayname()}</Label>
			<Input
				id="mcp-display-name"
				bind:value={displayName}
				placeholder={m.mcpservers_displaynameplaceholder()}
				autocomplete="off"
				enterkeyhint="next"
				required
				disabled={addAction.isLoading}
			/>
		</div>

		<div class="space-y-2">
			<Label for="mcp-server-url">{m.mcpservers_url()}</Label>
			<Input
				id="mcp-server-url"
				type="url"
				bind:value={serverUrl}
				placeholder={m.mcpservers_urlplaceholder()}
				autocomplete="off"
				spellcheck={false}
				enterkeyhint="next"
				required
				disabled={addAction.isLoading}
			/>
			<p class="text-muted-foreground text-xs">{m.mcpservers_urlhelp()}</p>
		</div>

		<div class="space-y-2">
			<Label for="mcp-transport">{m.mcpservers_transport()}</Label>
			<Select
				id="mcp-transport"
				value={transport}
				options={transportOptions}
				disabled={addAction.isLoading}
				onchange={(v) => (transport = v as McpTransportEnum)}
			/>
		</div>

		<div class="space-y-2">
			<Label for="mcp-token">{m.mcpservers_token()}</Label>
			<Input
				id="mcp-token"
				type="password"
				bind:value={bearerToken}
				autocomplete="off"
				spellcheck={false}
				enterkeyhint="done"
				required
				disabled={addAction.isLoading}
			/>
			<p class="text-muted-foreground text-xs">{m.mcpservers_tokenhelp()}</p>
		</div>

		<div class="flex justify-end gap-2 pt-2">
			<Button type="button" variant="outline" onclick={() => (addDialogOpen = false)} disabled={addAction.isLoading}>
				{m.common_cancel()}
			</Button>
			<Button type="submit" disabled={addAction.isLoading || !displayName.trim() || !serverUrl.trim() || !bearerToken}>
				{#if addAction.isLoading}
					<Spinner size="sm" class="mr-2" />
					{m.mcpservers_connecting()}
				{:else}
					{m.mcpservers_connect()}
				{/if}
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
