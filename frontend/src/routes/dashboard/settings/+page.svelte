<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };

	async function handleLogout() {
		await auth.logout();
	}
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { page } from '$app/state';
	import { type WorkspaceResponse as WorkspaceType } from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';
	import { Button } from '$lib/components/ui/button';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { Dialog } from '$lib/components/ui/dialog';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { Alert } from '$lib/components/ui/alert';
	import { LogOut, User, Users, CreditCard, KeyRound, ShieldCheck, Bell, Handshake } from 'lucide-svelte';
	import {
		AccountTab,
		TeamTab,
		BillingTab,
		ApiKeysTab,
		ComplianceTab,
		NotificationsTab,
		PartnerTab
	} from '$lib/components/settings';

	let { data } = $props();

	// Tab state — persisted via URL query parameter so it survives language switches
	type Tab = 'account' | 'team' | 'billing' | 'apikeys' | 'compliance' | 'notifications' | 'partner';
	const VALID_TABS: Tab[] = ['account', 'notifications', 'team', 'partner', 'billing', 'apikeys', 'compliance'];

	function getInitialTab(): Tab {
		const param = page.url.searchParams.get('tab');
		if (param && VALID_TABS.includes(param as Tab)) {
			return param as Tab;
		}
		return 'account';
	}

	let activeTab = $state<Tab>(getInitialTab());

	let announcedOutcome = false;
	$effect(() => {
		if (announcedOutcome) return;
		const topup = page.url.searchParams.get('topup');
		const checkout = page.url.searchParams.get('checkout');
		if (!topup && !checkout) return;
		announcedOutcome = true;

		if (topup === 'success') toast.success(m.billing_return_topup_success());
		else if (topup === 'fail') toast.error(m.billing_return_topup_fail());
		else if (checkout === 'success') toast.success(m.billing_return_checkout_success());
		else if (checkout === 'fail') toast.error(m.billing_return_checkout_fail());

		const url = new URL(page.url);
		url.searchParams.delete('topup');
		url.searchParams.delete('checkout');
		void goto(`${url.pathname}${url.search}`, { replaceState: true, noScroll: true, keepFocus: true });
	});

	$effect(() => {
		const param = page.url.searchParams.get('tab');
		const target: Tab = param && VALID_TABS.includes(param as Tab) ? (param as Tab) : 'account';
		if (target !== activeTab) activeTab = target; // follow external nav (e.g. a "top up" link from a dialog)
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
		const url = new URL(page.url);
		if (tab === 'account') {
			url.searchParams.delete('tab');
		} else {
			url.searchParams.set('tab', tab);
		}
		goto(url.toString(), { replaceState: true, noScroll: true });
	}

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

	// User state
	let currentUser = $state<{
		id: string;
		email: string;
		workspace_role: string;
	} | null>(null);
	let error = $state('');

	// Workspace state — initialized from load function
	let workspace = $state<WorkspaceType | null>(null);
	let workspaceName = $state('');
	$effect.pre(() => {
		workspace = data.workspace;
		workspaceName = data.workspace.name;
	});

	// Permission checks
	const isOwner = $derived(currentUser?.workspace_role === 'owner');
	const isAdmin = $derived(currentUser?.workspace_role === 'owner' || currentUser?.workspace_role === 'admin');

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

<div class="space-y-6">
	<PageHeader title={m.settings_title()} description={m.settings_subtitle()}>
		{#snippet actions()}
			<Button variant="outline" onclick={handleLogout}>
				<LogOut class="mr-2 h-4 w-4" />
				{m.nav_logout()}
			</Button>
		{/snippet}
	</PageHeader>

	<!-- Tabs: personal first (member-visible), then admin tabs by revisit frequency; compliance last.
	     The mobile tab bar scrolls horizontally — frequent tabs must sit before the fold. -->
	<TabNavigation
		tabs={[
			{ id: 'account', label: m.settings_account(), icon: User },
			{ id: 'notifications', label: m.settings_notifications(), icon: Bell },
			{ id: 'team', label: m.settings_team(), icon: Users },
			{ id: 'partner', label: m.settings_partner(), icon: Handshake, hidden: !isAdmin },
			{ id: 'billing', label: m.settings_billing(), icon: CreditCard, hidden: !isAdmin },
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

	{#if activeTab === 'billing' && isAdmin}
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
