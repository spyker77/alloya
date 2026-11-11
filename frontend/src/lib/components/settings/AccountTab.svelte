<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { goto } from '$app/navigation';
	import { setToken } from '#lib/api/client.js';
	import {
		deleteMyAccount,
		exportMyData,
		getMyConsents,
		updateMyConsents,
		updateMyProfile,
		updateWorkspace,
		type WorkspaceResponse as WorkspaceType
	} from '#lib/api/generated/index.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { SwitchRow } from '#lib/components/ui/switch-row/index.js';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { PasswordInput } from '#lib/components/ui/password-input/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import {
		Card,
		CardContent,
		CardDescription,
		CardFooter,
		CardHeader,
		CardTitle
	} from '#lib/components/ui/card/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Download } from '@lucide/svelte';
	import { downloadJson, formatDateISO, getErrorMessage } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';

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
			newPassword = '';
			confirmPassword = '';
			await auth.logout();
			toast.success(m.settings_passwordupdated());
			await goto('/login');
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
			downloadJson(`my-data-${formatDateISO(new Date())}.json`, data);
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
		marketingConsent = next;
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

	<div class="grid gap-6 @4xl:grid-cols-2">
		<Card>
			<form onsubmit={handleUpdateEmail}>
				<CardHeader>
					<CardTitle>{m.auth_email()}</CardTitle>
					<CardDescription>{m.settings_updateemaildesc()}</CardDescription>
				</CardHeader>
				<CardContent class="space-y-4">
					<Field label={m.auth_email()} required>
						{#snippet control(props)}
							<EmailInput
								{...props}
								autocomplete="email"
								enterkeyhint="done"
								bind:value={email}
								disabled={updateEmail.isLoading}
							/>
						{/snippet}
					</Field>
				</CardContent>
				<CardFooter>
					<ActionGroup layout="stack">
						<Button type="submit" loading={updateEmail.isLoading}>
							{m.settings_updateemail()}
						</Button>
					</ActionGroup>
				</CardFooter>
			</form>
		</Card>

		<Card>
			<form onsubmit={handleUpdatePassword}>
				<CardHeader>
					<CardTitle>{m.auth_password()}</CardTitle>
					<CardDescription>{m.settings_updatepassworddesc()}</CardDescription>
				</CardHeader>
				<CardContent class="space-y-4">
					<Field label={m.settings_newpassword()} required>
						{#snippet control(props)}
							<PasswordInput
								{...props}
								autocomplete="new-password"
								enterkeyhint="next"
								placeholder="••••••••"
								bind:value={newPassword}
								disabled={updatePassword.isLoading}
							/>
						{/snippet}
					</Field>
					<Field label={m.settings_confirmnewpassword()} required>
						{#snippet control(props)}
							<PasswordInput
								{...props}
								autocomplete="new-password"
								enterkeyhint="done"
								placeholder="••••••••"
								bind:value={confirmPassword}
								disabled={updatePassword.isLoading}
							/>
						{/snippet}
					</Field>
				</CardContent>
				<CardFooter>
					<ActionGroup layout="stack">
						<Button type="submit" loading={updatePassword.isLoading}>
							{m.settings_updatepassword()}
						</Button>
					</ActionGroup>
				</CardFooter>
			</form>
		</Card>
	</div>

	{#if isAdmin && workspace}
		<Card>
			<form onsubmit={handleUpdateWorkspace}>
				<CardHeader>
					<CardTitle>{m.settings_workspace()}</CardTitle>
					<CardDescription>{m.settings_workspacedesc()}</CardDescription>
				</CardHeader>
				<CardContent class="space-y-4">
					<Field label={m.settings_workspacename()} required>
						{#snippet control(props)}
							<Input {...props} bind:value={workspaceName} disabled={updateWorkspaceAction.isLoading} />
						{/snippet}
					</Field>
				</CardContent>
				<CardFooter>
					<ActionGroup layout="stack">
						<Button type="submit" loading={updateWorkspaceAction.isLoading}>
							{m.common_save()}
						</Button>
					</ActionGroup>
				</CardFooter>
			</form>
		</Card>
	{/if}

	<Card>
		<CardHeader>
			<CardTitle>{m.settings_consent_section_title()}</CardTitle>
			<CardDescription>{m.settings_consent_section_desc()}</CardDescription>
		</CardHeader>
		<CardContent class="divide-border divide-y">
			{#if loadConsents.error}
				<LoadError message={loadConsents.error} onRetry={() => loadConsents.run()} />
			{:else}
				<SwitchRow
					checked={marketingConsent}
					onchange={handleMarketingToggle}
					loading={loadConsents.isLoading}
					disabled={consentSaving}
					title={m.settings_consent_marketing_title()}
					description={m.settings_consent_marketing_desc()}
				/>
			{/if}
			<div class="flex flex-col gap-4 py-4 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
				<div class="space-y-0.5">
					<p class="text-sm font-medium">{m.settings_dataexport_title()}</p>
					<p class="text-muted-foreground text-sm">{m.settings_dataexport_desc()}</p>
				</div>
				<ActionGroup layout="stack" class="shrink-0">
					<Button variant="outline" onclick={() => exportData.run()} loading={exportData.isLoading}>
						{#if !exportData.isLoading}
							<Download class="mr-2 h-4 w-4" />
						{/if}
						{m.settings_dataexport_button()}
					</Button>
				</ActionGroup>
			</div>
		</CardContent>
	</Card>

	<Card class="border-destructive/30">
		<CardHeader>
			<CardTitle class="text-error-700">{m.settings_dangerzone()}</CardTitle>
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
		<CardFooter>
			<ActionGroup layout="stack">
				{#if showDeleteConfirm}
					<Button
						variant="destructive"
						onclick={handleDeleteAccount}
						loading={deleteAccount.isLoading}
						disabled={!currentUser?.email || deleteConfirmText !== currentUser.email}
					>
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
					<Button
						variant="outline"
						class="text-muted-foreground hover:text-destructive focus-visible:text-destructive focus-visible:ring-destructive"
						onclick={() => (showDeleteConfirm = true)}
					>
						{m.settings_deleteaccount()}
					</Button>
				{/if}
			</ActionGroup>
		</CardFooter>
	</Card>
</div>
