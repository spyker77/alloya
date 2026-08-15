<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import { integrationStatusLabel, translateKey } from '$lib/i18n/lookups-dashboard';
	import { createConnection, deleteConnection, listConnections } from '$lib/api/generated';
	import type {
		IntegrationConnectionResponse as IntegrationConnection,
		IntegrationProviderSchema as IntegrationProviderInfo,
		IntegrationStatusEnum as IntegrationStatus
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { LoadError } from '$lib/components/ui/load-error';
	import { McpServers } from '$lib/components/mcp-servers';
	import { Button } from '$lib/components/ui/button';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { Badge, type BadgeVariant } from '$lib/components/ui/badge';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Dialog } from '$lib/components/ui/dialog';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { Input } from '$lib/components/ui/input';
	import { Alert } from '$lib/components/ui/alert';
	import { ExternalLink, Plus, Unplug } from 'lucide-svelte';
	import { getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { isComingSoon } from '$lib/data/integration-status';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';

	let { data } = $props();

	let showAddServer = $state(false);

	// Active providers first, coming-soon last — keeps the catalog scannable as more providers ship.
	let providers = $derived<IntegrationProviderInfo[]>(
		data.providers.toSorted((a, b) => Number(isComingSoon(a.provider)) - Number(isComingSoon(b.provider)))
	);
	// Writable derived: tracks data.connections, override locally via refreshConnections().
	let connections = $derived<IntegrationConnection[]>(data.connections);
	let loadError = $state('');

	// Connect dialog state
	let connectDialogOpen = $state(false);
	let activeProvider = $state<IntegrationProviderInfo | null>(null);
	let displayName = $state('');
	let credentials = $state<Record<string, string>>({});
	let saveError = $state('');

	let deleteTarget = $state<IntegrationConnection | null>(null);
	let deleteDialogOpen = $state(false);

	function openConnectDialog(provider: IntegrationProviderInfo) {
		activeProvider = provider;
		displayName = '';
		credentials = Object.fromEntries(provider.auth_method.fields.map((f) => [f.key, '']));
		saveError = '';
		connectDialogOpen = true;
	}

	function closeConnectDialog() {
		connectDialogOpen = false;
		activeProvider = null;
		displayName = '';
		credentials = {};
		saveError = '';
	}

	function openDeleteDialog(connection: IntegrationConnection) {
		deleteTarget = connection;
		deleteDialogOpen = true;
	}

	async function refreshConnections() {
		try {
			const response = await listConnections({ throwOnError: true });
			connections = response.items;
			loadError = '';
		} catch (err) {
			loadError = getErrorMessage(err, m.integrations_loaderror());
		}
	}

	const connectAction = createResource(
		async () => {
			if (!activeProvider) return;
			await createConnection({
				body: {
					provider: activeProvider.provider,
					display_name: displayName.trim() || translateKey(activeProvider.name_i18n_key),
					credentials
				},
				throwOnError: true
			});
			toast.success(m.integrations_savedsuccess());
			closeConnectDialog();
			await refreshConnections();
		},
		{ onError: (err) => getErrorMessage(err, m.integrations_savederror()) }
	);

	$effect(() => {
		if (connectAction.error) saveError = connectAction.error;
	});

	const deleteAction = createResource(
		async () => {
			if (!deleteTarget) return;
			await deleteConnection({ path: { connection_id: deleteTarget.id }, throwOnError: true });
			deleteDialogOpen = false;
			deleteTarget = null;
			await refreshConnections();
		},
		{ onError: (err) => getErrorMessage(err, m.integrations_deleteerror()) }
	);

	$effect(() => {
		if (deleteAction.error) toast.error(deleteAction.error);
	});

	async function submitConnect() {
		saveError = '';
		await connectAction.run();
	}

	async function confirmDelete() {
		await deleteAction.run();
	}

	function statusVariant(status: IntegrationStatus): BadgeVariant {
		switch (status) {
			case 'active':
				return 'success';
			case 'needs_reauth':
				return 'warning';
			case 'error':
				return 'destructive';
			default:
				return 'secondary';
		}
	}
</script>

<DashboardPageMeta title={m.integrations_title()} />

<div class="space-y-6">
	<PageHeader title={m.integrations_title()} description={m.integrations_subtitle()}>
		{#snippet actions()}
			<Button onclick={() => (showAddServer = true)}>
				<Plus class="mr-2 h-4 w-4" />
				{m.mcpservers_add()}
			</Button>
		{/snippet}
	</PageHeader>

	{#if loadError}
		<LoadError message={loadError} onRetry={refreshConnections} />
	{/if}

	<McpServers bind:showAddDialog={showAddServer} initialConnections={data.mcpConnections} />

	<!-- ── Provider catalog (connected accounts merged inline per card) ── -->
	<Card>
		<CardHeader>
			<CardTitle>{m.integrations_catalog_title()}</CardTitle>
			<CardDescription>{m.integrations_catalog_desc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-3">
				{#each providers as provider (provider.provider)}
					{@const providerConnections = connections.filter((c) => c.provider === provider.provider)}
					{@const comingSoon = isComingSoon(provider.provider)}
					{@const isMarketplace = provider.auth_method.type === 'marketplace_install'}
					{@const providerLabel = translateKey(provider.name_i18n_key)}
					<Card
						class={comingSoon ? 'flex flex-col opacity-60' : 'flex flex-col'}
						aria-disabled={comingSoon || undefined}
					>
						<CardHeader>
							<div class="flex items-start gap-3">
								<img
									src="/images/integrations/{provider.provider}.webp"
									alt=""
									class={comingSoon
										? 'h-10 w-10 shrink-0 rounded-lg object-contain grayscale'
										: 'h-10 w-10 shrink-0 rounded-lg object-contain'}
								/>
								<div class="min-w-0 flex-1">
									<CardTitle>{translateKey(provider.name_i18n_key)}</CardTitle>
									<CardDescription class="mt-1">
										{translateKey(provider.description_i18n_key)}
									</CardDescription>
								</div>
							</div>
						</CardHeader>
						<CardContent class="mt-auto flex flex-col gap-3 pt-0">
							{#if comingSoon}
								<Button variant="outline" size="sm" disabled aria-disabled="true">
									{m.integrations_comingsoon()}
								</Button>
							{:else}
								{#if providerConnections.length > 0}
									<ul class="space-y-2">
										{#each providerConnections as connection (connection.id)}
											<li class="bg-muted/30 flex items-start gap-2 rounded-lg p-2.5">
												<div class="min-w-0 flex-1">
													<div class="flex flex-wrap items-center gap-2">
														<span class="truncate text-sm font-medium">{connection.display_name}</span>
														<Badge variant={statusVariant(connection.status)}>
															{integrationStatusLabel(connection.status)}
														</Badge>
													</div>
													{#if connection.last_error}
														<p class="text-error-700 mt-1 text-xs">{connection.last_error}</p>
													{/if}
												</div>
												<Button
													variant="ghost"
													size="icon"
													class="text-muted-foreground hover:text-destructive hover:bg-destructive/10 shrink-0"
													onclick={() => openDeleteDialog(connection)}
													aria-label={m.integrations_delete()}
												>
													<Unplug class="h-4 w-4" />
												</Button>
											</li>
										{/each}
									</ul>
								{/if}
								{#if isMarketplace && provider.marketplace_listing_url}
									<Button
										variant="outline"
										size="sm"
										href={provider.marketplace_listing_url}
										target="_blank"
										rel="noopener noreferrer"
										title={m.integrations_opensinnewtab()}
										aria-label={m.integrations_connectviamarketplace({ provider: providerLabel })}
									>
										<ExternalLink class="h-4 w-4" />
										{providerConnections.length > 0 ? m.integrations_connectmore() : m.integrations_connectbutton()}
									</Button>
								{:else}
									<Button variant="outline" size="sm" onclick={() => openConnectDialog(provider)}>
										<Plus class="h-4 w-4" />
										{providerConnections.length > 0 ? m.integrations_connectmore() : m.integrations_connectbutton()}
									</Button>
								{/if}
							{/if}
						</CardContent>
					</Card>
				{/each}
			</div>
		</CardContent>
	</Card>
</div>

<!-- ── Connect dialog ─────────────────────────────────────────────── -->
<Dialog
	bind:open={connectDialogOpen}
	title={activeProvider
		? m.integrations_connectprovider({ provider: translateKey(activeProvider.name_i18n_key) })
		: m.integrations_connect()}
	description={activeProvider ? translateKey(activeProvider.description_i18n_key) : undefined}
	onOpenChange={(open) => {
		if (!open) closeConnectDialog();
	}}
>
	{#if activeProvider}
		<form
			onsubmit={(e) => {
				e.preventDefault();
				submitConnect();
			}}
			class="space-y-4"
		>
			{#if saveError}
				<Alert variant="error">{saveError}</Alert>
			{/if}

			<div class="space-y-1">
				<label for="integration-display-name" class="text-sm font-medium">
					{m.integrations_displayname()}
				</label>
				<Input
					id="integration-display-name"
					bind:value={displayName}
					placeholder={m.integrations_displaynameplaceholder()}
					autocomplete="off"
					enterkeyhint="next"
					required
				/>
				<p class="text-muted-foreground text-xs">{m.integrations_displaynamehelp()}</p>
			</div>

			{#each activeProvider.auth_method.fields as field (field.key)}
				<div class="space-y-1">
					<label for={`integration-field-${field.key}`} class="text-sm font-medium">
						{translateKey(field.label_i18n_key)}
					</label>
					<Input
						id={`integration-field-${field.key}`}
						type={field.kind === 'secret' ? 'password' : field.kind === 'url' ? 'url' : 'text'}
						bind:value={credentials[field.key]}
						placeholder={field.placeholder}
						required={field.required}
						autocomplete="off"
						spellcheck={false}
						enterkeyhint="next"
					/>
					{#if field.help_i18n_key}
						<p class="text-muted-foreground text-xs">{translateKey(field.help_i18n_key)}</p>
					{/if}
				</div>
			{/each}

			<div class="flex justify-end gap-2 pt-2">
				<Button type="button" variant="outline" onclick={closeConnectDialog} disabled={connectAction.isLoading}>
					{m.integrations_cancel()}
				</Button>
				<Button type="submit" disabled={connectAction.isLoading}>
					{#if connectAction.isLoading}
						<Spinner size="sm" />
						{m.integrations_connecting()}
					{:else}
						{m.integrations_connect()}
					{/if}
				</Button>
			</div>
		</form>
	{/if}
</Dialog>

<!-- ── Delete confirm ─────────────────────────────────────────────── -->
<ConfirmDialog
	bind:open={deleteDialogOpen}
	title={m.integrations_confirmdelete()}
	description={m.integrations_confirmdeletedesc()}
	cancelLabel={m.integrations_cancel()}
	confirmLabel={m.integrations_delete()}
	loading={deleteAction.isLoading}
	onConfirm={confirmDelete}
/>
