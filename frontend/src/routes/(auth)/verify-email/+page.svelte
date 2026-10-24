<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import {
		previewVerification,
		verifyEmail as apiVerifyEmail,
		resendVerification as apiResendVerification
	} from '#lib/api/generated/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { CircleCheck, CircleAlert, Mail } from '@lucide/svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';

	let email = $state('');
	let verified = $state(false);
	let resent = $state(false);

	const token = $derived(page.url.searchParams.get('token'));

	const loadLink = createResource(
		async () => {
			if (!token) return;
			const preview = await previewVerification({ body: { token }, throwOnError: true });
			email = preview.email;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	const confirmEmail = createResource(
		async () => {
			if (!token) return;
			await apiVerifyEmail({ body: { token }, throwOnError: true });
			verified = true;
			reachGoal(MetrikaGoal.EmailVerified);
			if (auth.state.isAuthenticated) await auth.refreshUser();
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	const resend = createResource(
		async () => {
			if (!email) return;
			await apiResendVerification({ body: { email }, throwOnError: true });
			resent = true;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	let previewedToken: string | null = null;
	$effect(() => {
		if (!token || previewedToken === token) return;
		previewedToken = token;
		void loadLink.run();
	});

	let dashboardButton = $state<HTMLElement | null>(null);
	$effect(() => {
		if (verified) dashboardButton?.querySelector<HTMLElement>('a, button')?.focus();
	});

	const linkIsUsable = $derived(Boolean(token) && Boolean(email));
	const linkUnavailable = $derived(!token || Boolean(loadLink.error));
	const isLoading = $derived(Boolean(token) && !email && !loadLink.error);
</script>

<svelte:head>
	<title>{m.auth_verifyemail()} · {m.meta_titlesuffix()}</title>
</svelte:head>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	{#if verified}
		<div role="status" class="contents">
			<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_verifyemail_done()}</CardTitle>
			<CardDescription class="text-muted-foreground">{m.auth_verifyemail_done_desc()}</CardDescription>
		</div>
	{:else if linkUnavailable}
		<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_verifyemail_invalid()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_verifyemail_invalid_desc()}</CardDescription>
	{:else}
		<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_verifyemail()}</CardTitle>
		<CardDescription class="text-muted-foreground">
			{isLoading ? m.auth_verifyemail_loading() : m.auth_verifyemail_subtitle({ email })}
		</CardDescription>
	{/if}
</CardHeader>

{#if verified}
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-success-muted flex h-16 w-16 items-center justify-center rounded-full">
				<CircleCheck class="text-success-700 h-8 w-8" />
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<div class="contents" bind:this={dashboardButton}>
			<Button variant="default" class="w-full" onclick={() => goto('/dashboard')} data-testid="verify-to-dashboard">
				{m.auth_verifyemail_todashboard()}
			</Button>
		</div>
	</CardFooter>
{:else if linkUnavailable}
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-error/10 flex h-16 w-16 items-center justify-center rounded-full">
				<CircleAlert class="text-error-700 h-8 w-8" />
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		{#if resent}
			<Alert variant="success">{m.auth_verifyemail_resent()}</Alert>
		{/if}
		{#if token}
			<Button
				variant="default"
				class="w-full"
				disabled={loadLink.isLoading}
				onclick={() => {
					previewedToken = null;
					void loadLink.run();
				}}
				data-testid="verify-retry"
			>
				{#if loadLink.isLoading}
					<Spinner />
				{/if}
				{m.auth_verifyemail_retry()}
			</Button>
		{/if}
		<a href="/login" class="text-muted-foreground text-center text-sm transition-colors hover:brightness-125">
			{m.auth_backtologin()}
		</a>
	</CardFooter>
{:else}
	<CardContent class="space-y-4">
		{#if confirmEmail.error}
			<Alert variant="error" id="verify-error">{confirmEmail.error}</Alert>
		{/if}
		{#if resent}
			<Alert variant="success">{m.auth_verifyemail_resent()}</Alert>
		{/if}
		{#if resend.error}
			<Alert variant="error">{resend.error}</Alert>
		{/if}

		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-primary/10 flex h-16 w-16 items-center justify-center rounded-full">
				{#if isLoading}
					<Spinner class="text-primary h-8 w-8" />
				{:else}
					<Mail class="text-primary h-8 w-8" />
				{/if}
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<Button
			variant="default"
			class="w-full"
			disabled={!linkIsUsable || confirmEmail.isLoading}
			onclick={() => confirmEmail.run()}
			data-testid="verify-confirm"
		>
			{#if confirmEmail.isLoading}
				<Spinner />
			{/if}
			{confirmEmail.isLoading ? m.auth_verifyingemail() : m.auth_verifyemail_btn()}
		</Button>

		<button
			type="button"
			class="text-muted-foreground text-center text-sm transition-colors hover:brightness-125 disabled:pointer-events-none disabled:opacity-50 pointer-coarse:min-h-11"
			disabled={!email || resend.isLoading || resent}
			onclick={() => resend.run()}
			data-testid="verify-resend"
		>
			{resend.isLoading ? m.auth_verifyemail_sending() : m.auth_verifyemail_resend()}
		</button>
	</CardFooter>
{/if}
