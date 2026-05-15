<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { goto } from '$app/navigation';
	import { setToken } from '$lib/api/client';
	import {
		deleteMyAccount,
		updateMyProfile,
		updateWorkspace,
		type WorkspaceResponse as WorkspaceType
	} from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { PasswordInput } from '$lib/components/ui/password-input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Alert } from '$lib/components/ui/alert';
	import { getErrorMessage } from '$lib/utils';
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
			test_call_number: string | null | undefined;
		} | null;
		isAdmin: boolean;
		workspace: WorkspaceType | null;
		workspaceName: string;
	} = $props();

	let email = $state('');
	let newPassword = $state('');
	let confirmPassword = $state('');
	let testCallNumber = $state('');
	let error = $state('');
	let showDeleteConfirm = $state(false);
	let deleteConfirmText = $state('');

	$effect(() => {
		if (currentUser) {
			email = currentUser.email;
			testCallNumber = currentUser.test_call_number || '';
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

	const updateTestCallNumber = createResource(
		async () => {
			const user = await updateMyProfile({
				body: { test_call_number: testCallNumber || null },
				throwOnError: true
			});
			auth.setUser(user);
			toast.success(m.settings_testcallnumberupdated());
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

	$effect(() => surfaceErr(updateEmail.error));
	$effect(() => surfaceErr(updatePassword.error));
	$effect(() => surfaceErr(updateTestCallNumber.error));
	$effect(() => surfaceErr(updateWorkspaceAction.error));
	$effect(() => surfaceErr(deleteAccount.error));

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

	async function handleUpdateTestCallNumber(e: SubmitEvent) {
		e.preventDefault();
		await updateTestCallNumber.run();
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

	<!-- Test Call Number -->
	<Card>
		<form onsubmit={handleUpdateTestCallNumber}>
			<CardHeader>
				<CardTitle>{m.settings_testcallnumber()}</CardTitle>
				<CardDescription>{m.settings_testcallnumberdesc()}</CardDescription>
			</CardHeader>
			<CardContent class="space-y-4">
				<div class="space-y-2">
					<Label for="testCallNumber">{m.settings_phonenumber()}</Label>
					<PhoneInput
						id="testCallNumber"
						placeholder={m.common_phone_placeholder()}
						bind:value={testCallNumber}
						disabled={updateTestCallNumber.isLoading}
					/>
					<p class="text-muted-foreground text-xs">
						{m.settings_testcallnumberhint()}
					</p>
				</div>
			</CardContent>
			<CardFooter>
				<Button type="submit" disabled={updateTestCallNumber.isLoading}>
					{#if updateTestCallNumber.isLoading}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.common_save()}
				</Button>
			</CardFooter>
		</form>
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
