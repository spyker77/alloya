<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { beforeNavigate, goto } from '$app/navigation';
	import { page } from '$app/state';
	import { type WorkspaceResponse as WorkspaceType } from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { Alert } from '$lib/components/ui/alert';
	import { User, Users, CreditCard, Phone, KeyRound, ShieldCheck, Bell } from 'lucide-svelte';
	import {
		AccountTab,
		TeamTab,
		BillingTab,
		PhoneNumbersTab,
		ApiKeysTab,
		ComplianceTab,
		NotificationsTab
	} from '$lib/components/settings';

	let { data } = $props();

	// Tab state — persisted via URL query parameter so it survives language switches
	type Tab = 'account' | 'team' | 'billing' | 'phoneNumbers' | 'apikeys' | 'compliance' | 'notifications';
	const VALID_TABS: Tab[] = ['account', 'team', 'billing', 'phoneNumbers', 'apikeys', 'compliance', 'notifications'];

	function getInitialTab(): Tab {
		const param = page.url.searchParams.get('tab');
		if (param && VALID_TABS.includes(param as Tab)) {
			return param as Tab;
		}
		return 'account';
	}

	let activeTab = $state<Tab>(getInitialTab());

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

	// Unsaved-changes guard. Hoisted here (instead of inside individual tabs)
	// because tab switching conditionally unmounts children — the dirty
	// component is gone before its local beforeNavigate could fire. The shared
	// `unsavedChanges` store lets any child register dirty state with us.
	let showUnsavedDialog = $state(false);
	let pendingTab: Tab | null = null;
	let pendingNavigation: (() => void) | null = null;

	beforeNavigate((navigation) => {
		if (unsavedChanges.hasAny && !showUnsavedDialog) {
			navigation.cancel();
			pendingNavigation = () => {
				if (navigation.to?.url) goto(navigation.to.url.pathname + navigation.to.url.search);
			};
			showUnsavedDialog = true;
		}
	});

	$effect(() => {
		if (!unsavedChanges.hasAny) return;
		const handler = (e: BeforeUnloadEvent) => e.preventDefault();
		window.addEventListener('beforeunload', handler);
		return () => window.removeEventListener('beforeunload', handler);
	});

	function discardAndContinue() {
		unsavedChanges.clearAll();
		showUnsavedDialog = false;
		if (pendingTab) {
			commitTabSwitch(pendingTab);
			pendingTab = null;
		} else if (pendingNavigation) {
			pendingNavigation();
			pendingNavigation = null;
		}
	}

	function cancelNavigation() {
		showUnsavedDialog = false;
		pendingTab = null;
		pendingNavigation = null;
	}

	// User state
	let currentUser = $state<{
		id: string;
		email: string;
		workspace_role: string;
		test_call_number: string | null | undefined;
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

	// Reactively sync user data from auth store
	$effect(() => {
		const user = auth.state.user;
		if (user) {
			currentUser = {
				id: user.id,
				email: user.email,
				workspace_role: user.workspace_role,
				test_call_number: user.test_call_number
			};
		}
	});
</script>

<div class="space-y-6">
	<!-- Header -->
	<div>
		<h1 class="text-3xl font-bold tracking-tight text-balance">{m.settings_title()}</h1>
		<p class="text-muted-foreground text-pretty">{m.settings_subtitle()}</p>
	</div>

	<!-- Tabs: ordered by user journey (identity → team → infrastructure → integrations → operations → compliance) -->
	<TabNavigation
		tabs={[
			{ id: 'account', label: m.settings_account(), icon: User },
			{ id: 'notifications', label: m.settings_notifications(), icon: Bell },
			{ id: 'team', label: m.settings_team(), icon: Users },
			{ id: 'phoneNumbers', label: m.settings_phonenumbers(), icon: Phone, hidden: !isAdmin },
			{ id: 'apikeys', label: m.settings_apikeys(), icon: KeyRound, hidden: !isAdmin },
			{ id: 'billing', label: m.settings_billing(), icon: CreditCard, hidden: !isAdmin },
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

	{#if activeTab === 'phoneNumbers' && isAdmin}
		<PhoneNumbersTab />
	{/if}

	{#if activeTab === 'apikeys' && isAdmin}
		<ApiKeysTab />
	{/if}

	{#if activeTab === 'billing' && isAdmin}
		<BillingTab />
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
