<script lang="ts">
	import * as m from '$lib/i18n/messages';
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
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Alert } from '$lib/components/ui/alert';
	import { getErrorMessage } from '$lib/utils';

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

	// Account state
	let email = $state('');
	let newPassword = $state('');
	let confirmPassword = $state('');
	let testCallNumber = $state('');
	let error = $state('');
	let isLoading = $state(false);
	let isUpdatingTestCallNumber = $state(false);
	let isUpdatingWorkspace = $state(false);
	let showDeleteConfirm = $state(false);
	let deleteConfirmText = $state('');

	// Sync user data from props
	$effect(() => {
		if (currentUser) {
			email = currentUser.email;
			testCallNumber = currentUser.test_call_number || '';
		}
	});

	async function handleUpdateEmail(e: SubmitEvent) {
		e.preventDefault();
		isLoading = true;

		try {
			const user = await updateMyProfile({ body: { email }, throwOnError: true });
			auth.setUser(user);
			toast.success(m.settings_emailupdated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isLoading = false;
		}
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

		isLoading = true;

		try {
			await updateMyProfile({ body: { password: newPassword }, throwOnError: true });
			toast.success(m.settings_passwordupdated());
			newPassword = '';
			confirmPassword = '';
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isLoading = false;
		}
	}

	async function handleUpdateTestCallNumber(e: SubmitEvent) {
		e.preventDefault();
		isUpdatingTestCallNumber = true;

		try {
			const user = await updateMyProfile({
				body: { test_call_number: testCallNumber || null },
				throwOnError: true
			});
			auth.setUser(user);
			toast.success(m.settings_testcallnumberupdated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isUpdatingTestCallNumber = false;
		}
	}

	async function handleUpdateWorkspace(e: SubmitEvent) {
		e.preventDefault();
		isUpdatingWorkspace = true;

		try {
			workspace = await updateWorkspace({ body: { name: workspaceName }, throwOnError: true });
			toast.success(m.settings_workspaceupdated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isUpdatingWorkspace = false;
		}
	}

	async function handleDeleteAccount() {
		if (!currentUser?.email || deleteConfirmText !== currentUser.email) {
			error = m.settings_typedelete({ email: currentUser?.email ?? '' });
			return;
		}

		isLoading = true;
		error = '';

		try {
			await deleteMyAccount({ throwOnError: true });
			setToken(null);
			auth.logout();
			goto('/login');
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
			isLoading = false;
		}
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
						<Input id="workspaceName" bind:value={workspaceName} required disabled={isUpdatingWorkspace} />
					</div>
				</CardContent>
				<CardFooter>
					<Button type="submit" disabled={isUpdatingWorkspace}>
						{#if isUpdatingWorkspace}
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
						<Input id="email" type="email" bind:value={email} required disabled={isLoading} />
					</div>
				</CardContent>
				<CardFooter>
					<Button type="submit" disabled={isLoading}>
						{#if isLoading}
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
						<Input
							id="newPassword"
							type="password"
							placeholder="••••••••"
							bind:value={newPassword}
							required
							disabled={isLoading}
						/>
					</div>
					<div class="space-y-2">
						<Label for="confirmPassword">{m.settings_confirmnewpassword()}</Label>
						<Input
							id="confirmPassword"
							type="password"
							placeholder="••••••••"
							bind:value={confirmPassword}
							required
							disabled={isLoading}
						/>
					</div>
				</CardContent>
				<CardFooter>
					<Button type="submit" disabled={isLoading}>
						{#if isLoading}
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
						disabled={isUpdatingTestCallNumber}
					/>
					<p class="text-muted-foreground text-xs">
						{m.settings_testcallnumberhint()}
					</p>
				</div>
			</CardContent>
			<CardFooter>
				<Button type="submit" disabled={isUpdatingTestCallNumber}>
					{#if isUpdatingTestCallNumber}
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
					disabled={isLoading}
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
					disabled={isLoading || !currentUser?.email || deleteConfirmText !== currentUser.email}
				>
					{#if isLoading}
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
					disabled={isLoading}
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
