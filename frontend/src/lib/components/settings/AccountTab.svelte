<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { goto } from '$app/navigation';
	import { setToken } from '$lib/api/client';
	import {
		deleteMyAccount,
		exportMyData,
		getMyConsents,
		updateMyConsents,
		updateMyProfile,
		updateWorkspace,
		type WorkspaceResponse as WorkspaceType
	} from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Switch } from '$lib/components/ui/switch';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { PasswordInput } from '$lib/components/ui/password-input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Alert } from '$lib/components/ui/alert';
	import { Download } from 'lucide-svelte';
	import { downloadBlob, formatDateISO, getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';

	// Props
	let {
		currentUser,
		isAdmin,
		workspace = $bindable(),
		workspaceName = $bindable()
	}: {
		currentUser: {
			id: string;
			email: string;
			workspace_role: string;
		} | null;
		isAdmin: boolean;
		workspace: WorkspaceType | null;
		workspaceName: string;
	} = $props();

	let email = $state('');
	let newPassword = $state('');
	let confirmPassword = $state('');
	let error = $state('');
	let showDeleteConfirm = $state(false);
	let deleteConfirmText = $state('');
	let marketingConsent = $state(false);
	let consentSaving = $state(false);

	$effect(() => {
		if (currentUser) {
			email = currentUser.email;
		}
	});

	const onApiError = (err: unknown) => getErrorMessage(err, m.errors_generic());
	const surfaceErr = (msg: string) => {
		if (msg) toast.error(msg);
	};

	const updateEmail = createResource(
		async () => {
			const user = await updateMyProfile({ body: { email }, throwOnError: true });
			auth.setUser(user);
			toast.success(m.settings_emailupdated());
		},
		{ onError: onApiError }
	);

	const updatePassword = createResource(
		async () => {
			await updateMyProfile({ body: { password: newPassword }, throwOnError: true });
			toast.success(m.settings_passwordupdated());
			newPassword = '';
			confirmPassword = '';
		},
		{ onError: onApiError }
	);

	const updateWorkspaceAction = createResource(
		async () => {
			workspace = await updateWorkspace({ body: { name: workspaceName }, throwOnError: true });
			toast.success(m.settings_workspaceupdated());
		},
		{ onError: onApiError }
	);

	const deleteAccount = createResource(
		async () => {
			await deleteMyAccount({ throwOnError: true });
			setToken(null);
			auth.logout();
			goto('/login');
		},
		{ onError: onApiError }
	);

	const exportData = createResource(
		async () => {
			const data = await exportMyData({ throwOnError: true });
			const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
			downloadBlob(blob, `my-data-${formatDateISO(new Date())}.json`);
			toast.success(m.settings_dataexport_success());
		},
		{ onError: onApiError }
	);

	const loadConsents = createResource(
		async () => {
			const state = await getMyConsents({ throwOnError: true });
			marketingConsent = state.marketing_email;
		},
		{ immediate: true, onError: onApiError }
	);

	async function handleMarketingToggle(next: boolean) {
		marketingConsent = next; // optimistic; rolled back on failure
		consentSaving = true;
		try {
			await updateMyConsents({ body: { marketing_email: next }, throwOnError: true });
			toast.success(m.settings_consent_saved());
		} catch (err) {
			marketingConsent = !next;
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			consentSaving = false;
		}
	}

	$effect(() => surfaceErr(loadConsents.error));
	$effect(() => surfaceErr(updateEmail.error));
	$effect(() => surfaceErr(updatePassword.error));
	$effect(() => surfaceErr(updateWorkspaceAction.error));
	$effect(() => surfaceErr(deleteAccount.error));
	$effect(() => surfaceErr(exportData.error));

	async function handleUpdateEmail(e: SubmitEvent) {
		e.preventDefault();
		await updateEmail.run();
	}

	async function handleUpdatePassword(e: SubmitEvent) {
		e.preventDefault();
		error = '';
		if (newPassword !== confirmPassword) {
			error = m.settings_passwordmismatch();
			return;
		}
		if (newPassword.length < 8) {
			error = m.errors_validationerror();
			return;
		}
		await updatePassword.run();
	}

	async function handleUpdateWorkspace(e: SubmitEvent) {
		e.preventDefault();
		await updateWorkspaceAction.run();
	}

	async function handleDeleteAccount() {
		if (!currentUser?.email || deleteConfirmText !== currentUser.email) {
			error = m.settings_typedelete({ email: currentUser?.email ?? '' });
			return;
		}
		error = '';
		await deleteAccount.run();
	}
</script>

<div class="space-y-6">
	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	<div class="grid gap-6 lg:grid-cols-2">
		<!-- Update Email -->
		<Card>
			<form onsubmit={handleUpdateEmail}>
				<CardHeader>
					<CardTitle>{m.auth_email()}</CardTitle>
					<CardDescription>{m.settings_updateemaildesc()}</CardDescription>
				</CardHeader>
				<CardContent class="space-y-4">
					<div class="space-y-2">
						<Label for="email">{m.auth_email()}</Label>
						<EmailInput
							id="email"
							autocomplete="email"
							enterkeyhint="done"
							bind:value={email}
							required
							disabled={updateEmail.isLoading}
						/>
					</div>
				</CardContent>
				<CardFooter>
					<Button type="submit" disabled={updateEmail.isLoading}>
						{#if updateEmail.isLoading}
							<Spinner size="sm" class="mr-2" />
						{/if}
						{m.settings_updateemail()}
					</Button>
				</CardFooter>
			</form>
		</Card>

		<!-- Update Password -->
		<Card>
			<form onsubmit={handleUpdatePassword}>
				<CardHeader>
					<CardTitle>{m.auth_password()}</CardTitle>
					<CardDescription>{m.settings_updatepassworddesc()}</CardDescription>
				</CardHeader>
				<CardContent class="space-y-4">
					<div class="space-y-2">
						<Label for="newPassword">{m.settings_newpassword()}</Label>
						<PasswordInput
							id="newPassword"
							autocomplete="new-password"
							enterkeyhint="next"
							placeholder="••••••••"
							bind:value={newPassword}
							required
							disabled={updatePassword.isLoading}
						/>
					</div>
					<div class="space-y-2">
						<Label for="confirmPassword">{m.settings_confirmnewpassword()}</Label>
						<PasswordInput
							id="confirmPassword"
							autocomplete="new-password"
							enterkeyhint="done"
							placeholder="••••••••"
							bind:value={confirmPassword}
							required
							disabled={updatePassword.isLoading}
						/>
					</div>
				</CardContent>
				<CardFooter>
					<Button type="submit" disabled={updatePassword.isLoading}>
						{#if updatePassword.isLoading}
							<Spinner size="sm" class="mr-2" />
						{/if}
						{m.settings_updatepassword()}
					</Button>
				</CardFooter>
			</form>
		</Card>
	</div>

	<!-- Workspace Settings -->
	{#if isAdmin && workspace}
		<Card>
			<form onsubmit={handleUpdateWorkspace}>
				<CardHeader>
					<CardTitle>{m.settings_workspace()}</CardTitle>
					<CardDescription>{m.settings_workspacedesc()}</CardDescription>
				</CardHeader>
				<CardContent class="space-y-4">
					<div class="space-y-2">
						<Label for="workspaceName">{m.settings_workspacename()}</Label>
						<Input id="workspaceName" bind:value={workspaceName} required disabled={updateWorkspaceAction.isLoading} />
					</div>
				</CardContent>
				<CardFooter>
					<Button type="submit" disabled={updateWorkspaceAction.isLoading}>
						{#if updateWorkspaceAction.isLoading}
							<Spinner size="sm" class="mr-2" />
						{/if}
						{m.common_save()}
					</Button>
				</CardFooter>
			</form>
		</Card>
	{/if}

	<!-- Privacy & data rights -->
	<Card>
		<CardHeader>
			<CardTitle>{m.settings_consent_section_title()}</CardTitle>
			<CardDescription>{m.settings_consent_section_desc()}</CardDescription>
		</CardHeader>
		<CardContent class="divide-border divide-y">
			<!-- Marketing email consent -->
			<div class="flex items-center justify-between gap-4 py-4 first:pt-0">
				<div class="space-y-0.5">
					<p class="text-sm font-medium">{m.settings_consent_marketing_title()}</p>
					<p class="text-muted-foreground text-sm">{m.settings_consent_marketing_desc()}</p>
				</div>
				<Switch
					checked={marketingConsent}
					onchange={handleMarketingToggle}
					disabled={loadConsents.isLoading || consentSaving}
					aria-label={m.settings_consent_marketing_title()}
				/>
			</div>
			<!-- Data export -->
			<div class="flex items-center justify-between gap-4 py-4 last:pb-0">
				<div class="space-y-0.5">
					<p class="text-sm font-medium">{m.settings_dataexport_title()}</p>
					<p class="text-muted-foreground text-sm">{m.settings_dataexport_desc()}</p>
				</div>
				<Button variant="outline" onclick={() => exportData.run()} disabled={exportData.isLoading} class="shrink-0">
					{#if exportData.isLoading}
						<Spinner size="sm" class="mr-2" />
					{:else}
						<Download class="mr-2 h-4 w-4" />
					{/if}
					{m.settings_dataexport_button()}
				</Button>
			</div>
		</CardContent>
	</Card>

	<!-- Danger Zone -->
	<Card class="border-destructive/30">
		<CardHeader>
			<CardTitle class="text-destructive">{m.settings_dangerzone()}</CardTitle>
			<CardDescription>{m.settings_deleteaccountdescription()}</CardDescription>
		</CardHeader>
		{#if showDeleteConfirm}
			<CardContent class="space-y-4">
				<p class="text-muted-foreground text-sm">
					{m.settings_deleteaccountwarning()}
				</p>
				<Input
					type="text"
					placeholder={m.settings_typedelete({ email: currentUser?.email ?? '' })}
					bind:value={deleteConfirmText}
					disabled={deleteAccount.isLoading}
					class="max-w-md"
					aria-label={m.settings_typedelete({ email: currentUser?.email ?? '' })}
				/>
			</CardContent>
		{/if}
		<CardFooter class="flex gap-3">
			{#if showDeleteConfirm}
				<Button
					variant="destructive"
					onclick={handleDeleteAccount}
					disabled={deleteAccount.isLoading || !currentUser?.email || deleteConfirmText !== currentUser.email}
				>
					{#if deleteAccount.isLoading}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.common_confirm()}
				</Button>
				<Button
					variant="outline"
					onclick={() => {
						showDeleteConfirm = false;
						deleteConfirmText = '';
					}}
					disabled={deleteAccount.isLoading}
				>
					{m.common_cancel()}
				</Button>
			{:else}
				<Button variant="destructive" onclick={() => (showDeleteConfirm = true)}>
					{m.settings_deleteaccount()}
				</Button>
			{/if}
		</CardFooter>
	</Card>
</div>
