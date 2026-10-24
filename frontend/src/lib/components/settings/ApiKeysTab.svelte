<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { createApiKey, deactivateApiKey, listApiKeys, rotateApiKey } from '#lib/api/generated/index.js';
	import type { ApiKeyResponse as ApiKey, ApiKeyCreatedResponse as ApiKeyCreated } from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { RowActions } from '#lib/components/ui/row-actions/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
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
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { applySortDirection, formatDate, getErrorMessage, toggleSort, type SortDirection } from '#lib/utils/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Plus, KeyRound, CircleCheck, RotateCcw, Trash2, X } from '@lucide/svelte';

	let apiKeys = $state<ApiKey[]>([]);

	type KeySortColumn = 'name' | 'access' | 'lastused' | 'expires';
	let keySortColumn = $state<KeySortColumn | null>(null);
	let keySortDirection = $state<SortDirection>('asc');

	function handleKeySort(column: KeySortColumn) {
		const result = toggleSort(keySortColumn, keySortDirection, column, ['lastused', 'expires']);
		keySortColumn = result.column;
		keySortDirection = result.direction;
	}

	const sortedApiKeys = $derived.by(() => {
		if (!keySortColumn) return apiKeys;
		return [...apiKeys].sort((a, b) => {
			let comparison = 0;
			switch (keySortColumn) {
				case 'name':
					comparison = a.name.localeCompare(b.name);
					break;
				case 'access':
					comparison = a.role.localeCompare(b.role);
					break;
				case 'lastused':
					comparison = (a.last_used_at ?? '').localeCompare(b.last_used_at ?? '');
					break;
				case 'expires':
					comparison = (a.expires_at ?? '').localeCompare(b.expires_at ?? '');
					break;
			}
			return applySortDirection(comparison, keySortDirection);
		});
	});
	let showCreateApiKey = $state(false);
	let newApiKeyName = $state('');
	let newApiKeyExpiry = $state<number | null>(null);
	let isCreatingApiKey = $state(false);
	let createdApiKey = $state<ApiKeyCreated | null>(null);
	let createdByRotation = $state(false);
	let apiKeyActionInProgress = $state<string | null>(null);

	let showRotateDialog = $state(false);
	let showDeleteDialog = $state(false);
	let pendingKeyId = $state<string | null>(null);

	let newApiKeyRole = $state<'member' | 'admin'>('member');

	const apiKeyRoleOptions = $derived([
		{ value: 'member', label: m.settings_apikeyaccessmembershort() },
		{ value: 'admin', label: m.settings_apikeyaccessadminshort() }
	]);

	const roleLabels: Record<string, () => string> = {
		member: m.settings_apikeyaccessmembershort,
		admin: m.settings_apikeyaccessadminshort
	};

	const roleDescriptions: Record<string, () => string> = {
		member: m.settings_apikeyaccessmember,
		admin: m.settings_apikeyaccessadmin
	};

	const selectedRoleDescription = $derived((roleDescriptions[newApiKeyRole] ?? roleDescriptions.member)());

	const apiKeyExpiryOptions = $derived([
		{ value: 'none', label: m.settings_noexpiry() },
		{ value: '30', label: `30 ${m.time_days()}` },
		{ value: '90', label: `90 ${m.time_days()}` },
		{ value: '365', label: `1 ${m.settings_year()}` }
	]);

	const apiKeysLoad = createResource(
		async () => {
			const response = await listApiKeys({ query: { page: 1, page_size: 100 }, throwOnError: true });
			apiKeys = response.items;
		},
		{ immediate: true, onError: () => m.errors_loadingdata(), toast: true }
	);

	async function handleCreateApiKey(e: SubmitEvent) {
		e.preventDefault();
		isCreatingApiKey = true;

		try {
			const key = await createApiKey({
				body: { name: newApiKeyName, expires_in_days: newApiKeyExpiry, role: newApiKeyRole },
				throwOnError: true
			});
			createdApiKey = key;
			apiKeys = [...apiKeys, key];
			showCreateApiKey = false;
			newApiKeyName = '';
			newApiKeyExpiry = null;
			newApiKeyRole = 'member';
			createdByRotation = false;
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isCreatingApiKey = false;
		}
	}

	function handleRotateApiKey(keyId: string) {
		pendingKeyId = keyId;
		showRotateDialog = true;
	}

	async function confirmRotateApiKey() {
		if (!pendingKeyId) return;
		const keyId = pendingKeyId;
		showRotateDialog = false;
		pendingKeyId = null;
		apiKeyActionInProgress = keyId;
		try {
			const newKey = await rotateApiKey({ path: { key_id: keyId }, throwOnError: true });
			createdApiKey = newKey;
			createdByRotation = true;
			apiKeys = apiKeys.map((k) => (k.id === keyId ? newKey : k));
			toast.success(m.settings_apikeyrotated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			apiKeyActionInProgress = null;
		}
	}

	function handleDeleteApiKey(keyId: string) {
		pendingKeyId = keyId;
		showDeleteDialog = true;
	}

	async function confirmDeleteApiKey() {
		if (!pendingKeyId) return;
		const keyId = pendingKeyId;
		showDeleteDialog = false;
		pendingKeyId = null;
		apiKeyActionInProgress = keyId;
		try {
			await deactivateApiKey({ path: { key_id: keyId }, throwOnError: true });
			apiKeys = apiKeys.filter((k) => k.id !== keyId);
			toast.success(m.settings_apikeydeleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			apiKeyActionInProgress = null;
		}
	}
</script>

<Card>
	<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
		<div class="space-y-1.5">
			<CardTitle>{m.settings_apikeystitle()}</CardTitle>
			<CardDescription>{m.settings_apikeysdesc()}</CardDescription>
		</div>
		<Button onclick={() => (showCreateApiKey = true)}>
			<Plus class="mr-2 h-4 w-4" />
			{m.settings_createapikey()}
		</Button>
	</CardHeader>
	<CardContent>
		{#if createdApiKey}
			<div class="bg-success-muted mb-6 rounded-xl p-4">
				<div class="flex items-start gap-3">
					<CircleCheck class="text-success-700 mt-0.5 h-5 w-5 shrink-0" />
					<div class="min-w-0 flex-1">
						<h4 class="text-success-700 font-medium">
							{createdByRotation ? m.settings_apikeyrotated() : m.settings_apikeycreatedtitle()}
						</h4>
						<p class="text-muted-foreground mt-1 text-sm">{m.settings_apikeycreateddesc()}</p>
						<div class="mt-3 flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center">
							<code class="bg-background/60 min-w-0 flex-1 rounded-md px-3 py-2 font-mono text-sm break-all"
								>{createdApiKey.key}</code
							>
							<CopyButton text={createdApiKey.key} label={m.common_copy()} class="shrink-0 self-stretch sm:self-auto" />
						</div>
					</div>
					<button
						type="button"
						onclick={() => (createdApiKey = null)}
						class="text-muted-foreground hover:text-foreground inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full pointer-coarse:h-11 pointer-coarse:w-11"
						aria-label={m.common_close()}
					>
						<X class="h-4 w-4" />
					</button>
				</div>
			</div>
		{/if}

		{#if apiKeysLoad.isLoading}
			<SkeletonTable columns={5} />
		{:else if apiKeysLoad.error}
			<LoadError onRetry={() => apiKeysLoad.run()} />
		{:else if apiKeys.length === 0}
			<SectionEmpty icon={KeyRound} title={m.settings_noapikeys()} description={m.settings_noapikeysdesc()} />
		{:else}
			<div class="overflow-x-auto">
				<Table>
					<TableHeader>
						<TableRow>
							<SortableTableHead
								column="name"
								label={m.settings_apikeyname()}
								sortColumn={keySortColumn}
								sortDirection={keySortDirection}
								ontoggle={handleKeySort}
							/>
							<TableHead>{m.settings_apikeyprefix()}</TableHead>
							<SortableTableHead
								column="access"
								label={m.settings_apikeyaccess()}
								sortColumn={keySortColumn}
								sortDirection={keySortDirection}
								ontoggle={handleKeySort}
							/>
							<SortableTableHead
								column="lastused"
								label={m.settings_apikeylastused()}
								sortColumn={keySortColumn}
								sortDirection={keySortDirection}
								ontoggle={handleKeySort}
							/>
							<SortableTableHead
								column="expires"
								label={m.settings_apikeyexpires()}
								sortColumn={keySortColumn}
								sortDirection={keySortDirection}
								ontoggle={handleKeySort}
							/>
							<TableHead class="text-right">{m.common_actions()}</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each sortedApiKeys as key (key.id)}
							<TableRow>
								<TableCell class="font-medium">{key.name}</TableCell>
								<TableCell>
									<code class="bg-muted rounded-sm px-2 py-1 font-mono text-sm">{key.key_prefix}...</code>
								</TableCell>
								<TableCell>
									<Badge variant="secondary">{(roleLabels[key.role] ?? roleLabels.member)()}</Badge>
								</TableCell>
								<TableCell>
									{key.last_used_at ? formatDate(key.last_used_at) : m.settings_never()}
								</TableCell>
								<TableCell>
									{#if key.expires_at}
										{formatDate(key.expires_at)}
									{:else}
										<Badge variant="outline">{m.settings_noexpiry()}</Badge>
									{/if}
								</TableCell>
								<TableCell class="text-right">
									<RowActions
										actions={[
											{
												label: m.settings_rotate(),
												icon: RotateCcw,
												busy: apiKeyActionInProgress === key.id,
												onclick: () => handleRotateApiKey(key.id)
											},
											{
												label: m.common_delete(),
												icon: Trash2,
												kind: 'destructive',
												disabled: apiKeyActionInProgress === key.id,
												onclick: () => handleDeleteApiKey(key.id)
											}
										]}
									/>
								</TableCell>
							</TableRow>
						{/each}
					</TableBody>
				</Table>
			</div>
		{/if}
	</CardContent>
</Card>

<Dialog bind:open={showCreateApiKey} title={m.settings_createapikey()}>
	<form onsubmit={handleCreateApiKey} class="space-y-4">
		<div class="space-y-2">
			<Label for="apiKeyName">{m.settings_apikeyname()}</Label>
			<Input
				id="apiKeyName"
				bind:value={newApiKeyName}
				placeholder={m.settings_apikeynameplaceholder()}
				autocomplete="off"
				enterkeyhint="done"
				required
				disabled={isCreatingApiKey}
			/>
		</div>
		<div class="space-y-2">
			<Label for="apiKeyExpiry">{m.settings_apikeyexpiry()}</Label>
			<Select
				id="apiKeyExpiry"
				value={newApiKeyExpiry === null ? 'none' : String(newApiKeyExpiry)}
				options={apiKeyExpiryOptions}
				disabled={isCreatingApiKey}
				onchange={(v) => (newApiKeyExpiry = v === 'none' ? null : Number(v))}
			/>
		</div>
		<div class="space-y-2">
			<Label for="apiKeyRole">{m.settings_apikeyaccess()}</Label>
			<Select
				id="apiKeyRole"
				value={newApiKeyRole}
				options={apiKeyRoleOptions}
				disabled={isCreatingApiKey}
				onchange={(v) => (newApiKeyRole = v as 'member' | 'admin')}
			/>
			<p class="text-muted-foreground text-xs">
				{selectedRoleDescription}
				<br />
				{m.settings_apikeyaccesshint()}
			</p>
		</div>
		<ActionGroup layout="stack" class="pt-4 sm:justify-end">
			<Button type="submit" disabled={isCreatingApiKey || !newApiKeyName}>
				{#if isCreatingApiKey}
					<Spinner size="sm" class="mr-2" />
				{/if}
				{m.common_create()}
			</Button>
			<Button variant="outline" type="button" onclick={() => (showCreateApiKey = false)} disabled={isCreatingApiKey}>
				{m.common_cancel()}
			</Button>
		</ActionGroup>
	</form>
</Dialog>

<ConfirmDialog
	bind:open={showRotateDialog}
	title={m.settings_rotateapikey_title()}
	description={m.settings_confirmrotateapikey()}
	loading={apiKeyActionInProgress !== null}
	onConfirm={confirmRotateApiKey}
/>

<ConfirmDialog
	bind:open={showDeleteDialog}
	title={m.settings_deleteapikey_title()}
	description={m.settings_confirmdeleteapikey()}
	loading={apiKeyActionInProgress !== null}
	onConfirm={confirmDeleteApiKey}
/>
