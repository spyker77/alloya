<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { attachByocSip } from '#lib/api/generated/index.js';
	import type {
		ByocSipCreate,
		PhoneNumberResponse as PhoneNumber,
		SipTransportEnum
	} from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { DisclosureButton } from '#lib/components/ui/disclosure-button/index.js';
	import { PUBLIC_SIP_UDP_ENDPOINT } from '$app/env/public';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { Cable, ShieldCheck } from '@lucide/svelte';
	import { validateE164, validateSipUri } from './helpers';

	interface Props {
		open: boolean;
		onAttached: (phone: PhoneNumber) => void;
		onClose: () => void;
		embedded?: boolean;
		busy?: boolean;
	}

	let { open, onAttached, onClose, embedded = false, busy = $bindable(false) }: Props = $props();

	let phoneNumber = $state('');
	let friendlyName = $state('');
	let sipUri = $state('');
	let preferredTransport = $state<SipTransportEnum>('udp');
	let sipUsername = $state('');
	let sipPassword = $state('');
	let outboundProxy = $state('');
	let showAdvanced = $state(false);
	let touched = $state<{ phoneNumber: boolean; sipUri: boolean }>({
		phoneNumber: false,
		sipUri: false
	});

	let isSubmitting = $state(false);
	$effect(() => {
		busy = isSubmitting;
	});

	let wasOpen = $state(false);
	$effect(() => {
		if (open && !wasOpen) reset();
		wasOpen = open;
	});

	const requiresTls = $derived(
		sipUri.trim().toLowerCase().startsWith('sips:') || outboundProxy.trim().toLowerCase().startsWith('sips:')
	);
	const sipTransport = $derived(requiresTls ? 'tls' : preferredTransport);
	const signalingAddress = $derived(
		sipTransport === 'udp' ? PUBLIC_SIP_UDP_ENDPOINT : PUBLIC_SIP_UDP_ENDPOINT.split(':')[0]
	);
	const phoneError = $derived(validateE164(phoneNumber));
	const sipUriError = $derived(validateSipUri(sipUri));
	const canSubmit = $derived(phoneError === null && sipUriError === null);

	function reset() {
		phoneNumber = '';
		friendlyName = '';
		sipUri = '';
		preferredTransport = 'udp';
		sipUsername = '';
		sipPassword = '';
		outboundProxy = '';
		showAdvanced = false;
		touched = { phoneNumber: false, sipUri: false };
	}

	function handleClose() {
		if (isSubmitting) return;
		reset();
		onClose();
	}

	async function handleSubmit(e: Event) {
		e.preventDefault();
		touched = { phoneNumber: true, sipUri: true };
		if (!canSubmit || isSubmitting) return;

		isSubmitting = true;
		try {
			const body: ByocSipCreate = {
				phone_number: phoneNumber.trim(),
				sip_uri: sipUri.trim(),
				sip_transport: sipTransport,
				sip_username: sipUsername.trim() || undefined,
				sip_password: sipPassword || undefined,
				sip_outbound_proxy: outboundProxy.trim() || undefined,
				friendly_name: friendlyName.trim() || undefined
			};

			const created = await attachByocSip({ body, throwOnError: true });

			onAttached(created);
			reset();
			onClose();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoattachsip()));
		} finally {
			isSubmitting = false;
		}
	}
</script>

{#snippet body()}
	<form onsubmit={handleSubmit} class="space-y-6">
		<div class="bg-muted/40 flex items-start gap-3 rounded-lg p-3">
			<Cable class="text-primary mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.75} />
			<p class="text-muted-foreground text-sm">{m.settings_phonebyoc_intro()}</p>
		</div>

		<div class="space-y-4">
			<h3 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
				{m.settings_phonebyoc_sectionidentity()}
			</h3>

			<div class="space-y-2">
				<Label for="byocPhoneNumber">{m.settings_phonebyoc_phonenumber()} *</Label>
				<Input
					id="byocPhoneNumber"
					type="tel"
					inputmode="tel"
					autocomplete="off"
					bind:value={phoneNumber}
					onblur={() => (touched.phoneNumber = true)}
					placeholder="+74951234567"
					disabled={isSubmitting}
					required
					aria-invalid={touched.phoneNumber && phoneError !== null}
					aria-describedby="byocPhoneNumberHint"
				/>
				{#if touched.phoneNumber && phoneError}
					<p id="byocPhoneNumberHint" class="text-error-700 text-xs" role="alert">
						{m.settings_phonebyoc_validation_e164()}
					</p>
				{:else}
					<p id="byocPhoneNumberHint" class="text-muted-foreground text-xs">{m.settings_phonebyoc_phonenumberhint()}</p>
				{/if}
			</div>

			<div class="space-y-2">
				<Label for="byocSipUri">{m.settings_phonebyoc_sipuri()} *</Label>
				<Input
					id="byocSipUri"
					type="text"
					autocomplete="off"
					autocapitalize="off"
					spellcheck={false}
					bind:value={sipUri}
					onblur={() => (touched.sipUri = true)}
					placeholder={m.settings_phonebyoc_sipuriplaceholder()}
					disabled={isSubmitting}
					required
					class="font-mono"
					aria-invalid={touched.sipUri && sipUriError !== null}
					aria-describedby="byocSipUriHint"
				/>
				{#if touched.sipUri && sipUriError}
					<p id="byocSipUriHint" class="text-error-700 text-xs" role="alert">
						{m.settings_phonebyoc_validation_sipuri()}
					</p>
				{:else}
					<p id="byocSipUriHint" class="text-muted-foreground text-xs">{m.settings_phonebyoc_sipurihint()}</p>
				{/if}
			</div>

			<div class="space-y-2">
				<Label for="byocSipTransport">{m.settings_phonebyoc_transport()}</Label>
				<Select
					id="byocSipTransport"
					bind:value={() => sipTransport, (value: SipTransportEnum) => (preferredTransport = value)}
					disabled={isSubmitting || requiresTls}
					options={[
						{ value: 'udp', label: 'UDP' },
						{ value: 'tcp', label: 'TCP' },
						{ value: 'tls', label: 'TLS' }
					]}
				/>
			</div>
		</div>

		<div class="space-y-4 border-t pt-5">
			<h3 class="text-muted-foreground flex items-center gap-2 text-xs font-semibold tracking-wide uppercase">
				<ShieldCheck class="size-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />
				{m.settings_phonebyoc_sectionauth()}
			</h3>

			<div class="grid gap-3 @xl:grid-cols-2">
				<div class="space-y-2">
					<Label for="byocSipUsername">{m.settings_phonebyoc_username()}</Label>
					<Input
						id="byocSipUsername"
						type="text"
						autocomplete="username"
						autocapitalize="off"
						spellcheck={false}
						bind:value={sipUsername}
						placeholder={m.settings_phonebyoc_usernameplaceholder()}
						disabled={isSubmitting}
					/>
				</div>
				<div class="space-y-2">
					<Label for="byocSipPassword">{m.settings_phonebyoc_password()}</Label>
					<Input
						id="byocSipPassword"
						type="password"
						autocomplete="new-password"
						bind:value={sipPassword}
						placeholder={m.settings_phonebyoc_passwordplaceholder()}
						disabled={isSubmitting}
					/>
				</div>
			</div>
			<p class="text-muted-foreground text-xs">{m.settings_phonebyoc_authhint()}</p>
			{#if signalingAddress}
				<div class="bg-muted/40 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-lg px-3 py-2">
					<div class="min-w-0">
						<p class="text-sm font-medium">{m.settings_phonebyoc_carrier_address()}</p>
						<p class="text-muted-foreground text-xs">
							{sipTransport === 'udp' ? m.settings_phonebyoc_udp_source() : m.settings_phonebyoc_dynamic_source()}
						</p>
					</div>
					<div class="flex items-center gap-2">
						<code class="font-mono text-sm tabular-nums">{signalingAddress}</code>
						<CopyButton
							text={signalingAddress}
							title={m.settings_phonebyoc_copy_address()}
							variant="ghost"
							size="icon"
						/>
					</div>
				</div>
			{/if}
		</div>

		<div class="space-y-2 border-t pt-5">
			<Label for="byocFriendlyName">{m.settings_friendlyname()}</Label>
			<Input
				id="byocFriendlyName"
				bind:value={friendlyName}
				placeholder={m.settings_friendlynameplaceholder()}
				disabled={isSubmitting}
			/>
		</div>

		<div class="border-t pt-5">
			<DisclosureButton
				label={m.settings_phonebyoc_advanced()}
				expanded={showAdvanced}
				onclick={() => (showAdvanced = !showAdvanced)}
				disabled={isSubmitting}
			/>

			{#if showAdvanced}
				<div class="mt-1.5 space-y-2 pointer-coarse:mt-0.5">
					<Label for="byocOutboundProxy">{m.settings_phonebyoc_outboundproxy()}</Label>
					<Input
						id="byocOutboundProxy"
						type="text"
						autocomplete="off"
						autocapitalize="off"
						spellcheck={false}
						bind:value={outboundProxy}
						placeholder={m.settings_phonebyoc_outboundproxyplaceholder()}
						disabled={isSubmitting}
						class="font-mono"
					/>
					<p class="text-muted-foreground text-xs">{m.settings_phonebyoc_outboundproxyhint()}</p>
				</div>
			{/if}
		</div>

		<ActionGroup layout="stack" class="border-t pt-4 sm:justify-end">
			<Button type="submit" disabled={!canSubmit || isSubmitting}>
				{#if isSubmitting}
					<Spinner size="sm" class="mr-2" />
					{m.settings_phonebyoc_connecting()}
				{:else}
					{m.settings_phonebyoc_connect()}
				{/if}
			</Button>
			{#if !embedded}
				<Button variant="outline" type="button" onclick={handleClose} disabled={isSubmitting}>
					{m.common_cancel()}
				</Button>
			{/if}
		</ActionGroup>
	</form>
{/snippet}

{#if embedded}
	{@render body()}
{:else}
	<Dialog
		{open}
		dismissible={!isSubmitting}
		title={m.settings_phonebyoc_title()}
		onOpenChange={(v) => {
			if (!v) handleClose();
		}}
	>
		{@render body()}
	</Dialog>
{/if}
