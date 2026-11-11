<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { WorkspaceRole } from '#lib/constants.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };

	async function handleLogout() {
		await auth.logout();
	}
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { type WorkspaceResponse as WorkspaceType } from '#lib/api/generated/index.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { unsavedChanges } from '#lib/stores/unsaved-changes.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { TabNavigation } from '#lib/components/ui/tab-navigation/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { LogOut, User, Users, CreditCard, KeyRound, ShieldCheck, Bell, Handshake } from '@lucide/svelte';
	import {
		AccountTab,
		TeamTab,
		BillingTab,
		ApiKeysTab,
		ComplianceTab,
		NotificationsTab,
		PartnerTab
	} from '#lib/components/settings/index.js';

	let { data } = $props();

	type Tab = 'account' | 'team' | 'billing' | 'apikeys' | 'compliance' | 'notifications' | 'partner';
	const VALID_TABS: Tab[] = ['account', 'notifications', 'team', 'partner', 'billing', 'apikeys', 'compliance'];
	const currentUrl = $derived(page.shallow?.url ?? page.url);

	function getInitialTab(): Tab {
		const param = currentUrl.searchParams.get('tab');
		if (param && VALID_TABS.includes(param as Tab)) {
			return param as Tab;
		}
		return 'account';
	}

	let activeTab = $state<Tab>(getInitialTab());

	let returnedFromPayment = $state(false);
	$effect(() => {
		if (returnedFromPayment) return;
		const topup = page.url.searchParams.get('topup');
		const checkout = page.url.searchParams.get('checkout');
		if (!topup && !checkout) return;
		returnedFromPayment = true;

		const url = new URL(page.url.href);
		url.searchParams.delete('topup');
		url.searchParams.delete('checkout');
		void goto(`${url.pathname}${url.search}`, { replace: true, reset: false });
	});

	$effect(() => {
		const param = currentUrl.searchParams.get('tab');
		const requested: Tab = param && VALID_TABS.includes(param as Tab) ? (param as Tab) : 'account';
		const target = requested === 'billing' && currentUser && !isOwner ? 'account' : requested;
		activeTab = target;
	});

	function switchTab(tab: Tab) {
		if (tab === activeTab) return;
		if (unsavedChanges.hasAny) {
			pendingTab = tab;
			showUnsavedDialog = true;
			return;
		}
		commitTabSwitch(tab);
	}

	function commitTabSwitch(tab: Tab) {
		activeTab = tab;
		const url = new URL(currentUrl.href);
		if (tab === 'account') {
			url.searchParams.delete('tab');
		} else {
			url.searchParams.set('tab', tab);
		}
		void goto(url.toString(), { replace: true, reset: false, shallow: true });
	}

	let settingsPanel: HTMLElement;
	let showUnsavedDialog = $state(false);
	let pendingTab: Tab | null = null;

	function discardAndContinue() {
		unsavedChanges.clearAll();
		showUnsavedDialog = false;
		if (pendingTab) {
			commitTabSwitch(pendingTab);
			pendingTab = null;
		}
	}

	function cancelNavigation() {
		showUnsavedDialog = false;
		pendingTab = null;
	}

	let currentUser = $state<{
		id: string;
		email: string;
		workspace_role: string;
	} | null>(null);
	let error = $state('');

	let workspace = $state<WorkspaceType | null>(null);
	let workspaceName = $state('');
	$effect.pre(() => {
		workspace = data.workspace;
		workspaceName = data.workspace.name;
	});

	const isOwner = $derived(currentUser?.workspace_role === WorkspaceRole.OWNER);
	const isAdmin = $derived(
		currentUser?.workspace_role === WorkspaceRole.OWNER || currentUser?.workspace_role === WorkspaceRole.ADMIN
	);

	$effect(() => {
		const user = auth.state.user;
		const role = auth.activeRole;
		if (user) {
			currentUser = {
				id: user.id,
				email: user.email,
				workspace_role: role ?? 'member'
			};
		}
	});
</script>

<DashboardPageMeta title={m.settings_title()} />

<div bind:this={settingsPanel} class="space-y-6">
	<PageHeader title={m.settings_title()} actionLayout="compact">
		{#snippet actions()}
			<Button variant="outline" onclick={handleLogout}>
				<LogOut class="mr-2 h-4 w-4" />
				{m.nav_logout()}
			</Button>
		{/snippet}
	</PageHeader>

	<TabNavigation
		tabs={[
			{ id: 'account', label: m.settings_account(), icon: User },
			{ id: 'notifications', label: m.settings_notifications(), icon: Bell },
			{ id: 'team', label: m.settings_team(), icon: Users },
			{ id: 'partner', label: m.settings_partner(), icon: Handshake, hidden: !isAdmin },
			{ id: 'billing', label: m.settings_billing(), icon: CreditCard, hidden: !isOwner },
			{ id: 'apikeys', label: m.settings_apikeys(), icon: KeyRound, hidden: !isAdmin },
			{ id: 'compliance', label: m.settings_compliance(), icon: ShieldCheck, hidden: !isAdmin }
		]}
		{activeTab}
		onTabChange={(tab) => switchTab(tab as Tab)}
	/>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#if activeTab === 'account'}
		<AccountTab {currentUser} {isAdmin} bind:workspace bind:workspaceName />
	{/if}

	{#if activeTab === 'notifications'}
		<NotificationsTab />
	{/if}

	{#if activeTab === 'team'}
		<TeamTab {currentUser} {isOwner} {isAdmin} />
	{/if}

	{#if activeTab === 'apikeys' && isAdmin}
		<ApiKeysTab />
	{/if}

	{#if activeTab === 'billing' && isOwner}
		{#if returnedFromPayment}
			<Alert>{m.billing_return_check_status()}</Alert>
		{/if}
		<BillingTab />
	{/if}

	{#if activeTab === 'partner' && isAdmin}
		<PartnerTab />
	{/if}

	{#if activeTab === 'compliance' && isAdmin}
		<ComplianceTab />
	{/if}
</div>

<Dialog
	open={showUnsavedDialog}
	onCloseAutoFocus={(event) => {
		const selected = settingsPanel?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]');
		if (selected) {
			event.preventDefault();
			selected.focus({ preventScroll: true });
		}
	}}
	title={m.common_unsavedchanges_title()}
	onOpenChange={(open) => {
		if (!open) cancelNavigation();
	}}
>
	<p class="text-muted-foreground mb-6">{m.common_unsavedchanges_description()}</p>
	<div class="flex justify-end gap-2">
		<Button variant="outline" onclick={cancelNavigation}>
			{m.common_unsavedchanges_keep()}
		</Button>
		<Button variant="destructive" onclick={discardAndContinue}>
			{m.common_unsavedchanges_discard()}
		</Button>
	</div>
</Dialog>
