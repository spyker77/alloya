<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { attachByocSip } from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		ByocSipCreate,
		PhoneNumberResponse as PhoneNumber,
		SipTransportEnum
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { getErrorMessage } from '$lib/utils';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Switch } from '$lib/components/ui/switch';
	import { ChevronDown, Phone, ShieldCheck } from 'lucide-svelte';
	import { canSubmitByocForm, validateE164, validateSipUri } from './helpers';

	interface Props {
		open: boolean;
		assistants: Assistant[];
		onAttached: (phone: PhoneNumber) => void;
		onClose: () => void;
	}

	let { open, assistants, onAttached, onClose }: Props = $props();

	// --- Form state. The dialog owns its own state (rather than accepting
	// bound values from the parent) so a Cancel + reopen always starts clean
	// without the parent having to remember to reset.
	let phoneNumber = $state('');
	let friendlyName = $state('');
	let assistantId = $state('');
	let sipUri = $state('');
	let sipTransport = $state<SipTransportEnum>('udp');
	let sipUsername = $state('');
	let sipPassword = $state('');
	let registerRequired = $state(true);
	let outboundProxy = $state('');
	let voiceEnabled = $state(true);
	let smsEnabled = $state(false);
	let showAdvanced = $state(false);

	// Track which fields have been blurred so we don't yell at the user
	// while they're still typing — inline errors only after first blur.
	let touched = $state<{ phoneNumber: boolean; sipUri: boolean }>({
		phoneNumber: false,
		sipUri: false
	});

	let isSubmitting = $state(false);

	// Defensive reset on every transition from closed → open. Belt-and-suspenders
	// pairing with the close-side reset() — guarantees that re-opening the
	// dialog (e.g. after the chooser routes back here) always presents a
	// fresh form regardless of whether the previous close path completed.
	let wasOpen = $state(false);
	$effect(() => {
		if (open && !wasOpen) reset();
		wasOpen = open;
	});

	const phoneError = $derived(touched.phoneNumber ? validateE164(phoneNumber) : null);
	const sipUriError = $derived(touched.sipUri ? validateSipUri(sipUri) : null);

	const canSubmit = $derived(
		canSubmitByocForm({
			phoneNumber,
			sipUri,
			username: sipUsername,
			password: sipPassword,
			requireRegister: registerRequired
		})
	);

	function reset() {
		phoneNumber = '';
		friendlyName = '';
		assistantId = '';
		sipUri = '';
		sipTransport = 'udp';
		sipUsername = '';
		sipPassword = '';
		registerRequired = true;
		outboundProxy = '';
		voiceEnabled = true;
		smsEnabled = false;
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
		// Mark both as touched so any final validation errors surface inline
		// even if the user never blurred them.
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
				sip_register_required: registerRequired,
				sip_outbound_proxy: outboundProxy.trim() || undefined,
				friendly_name: friendlyName.trim() || undefined,
				assistant_id: assistantId || undefined,
				capabilities: { voice: voiceEnabled, sms: smsEnabled }
			};

			const created = await attachByocSip({ body, throwOnError: true });

			// The backend returns a row with the resolved status (active or
			// failed). We hand it to the parent so it can update the list and
			// surface the right toast based on the resolved state.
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

<Dialog
	{open}
	title={m.settings_phonebyoc_title()}
	onOpenChange={(v) => {
		if (!v) handleClose();
	}}
>
	<form onsubmit={handleSubmit} class="space-y-6">
		<!-- Concise framing. Russian SMBs care that this preserves their
			 marketed number — the intro spells that out so the customer
			 doesn't have to guess what BYOC means. -->
		<div class="bg-muted/40 border-border/50 flex items-start gap-3 rounded-lg border p-3">
			<Phone class="text-primary mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.75} />
			<p class="text-muted-foreground text-sm">{m.settings_phonebyoc_intro()}</p>
		</div>

		<!-- Section: identity -->
		<div class="space-y-4">
			<Label class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
				{m.settings_phonebyoc_sectionidentity()}
			</Label>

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
					aria-invalid={phoneError !== null}
					aria-describedby="byocPhoneNumberHint"
				/>
				{#if phoneError}
					<p class="text-error text-xs" role="alert">{m.settings_phonebyoc_validation_e164()}</p>
				{:else}
					<p id="byocPhoneNumberHint" class="text-muted-foreground text-xs">
						{m.settings_phonebyoc_phonenumberhint()}
					</p>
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
					aria-invalid={sipUriError !== null}
					aria-describedby="byocSipUriHint"
				/>
				{#if sipUriError}
					<p class="text-error text-xs" role="alert">{m.settings_phonebyoc_validation_sipuri()}</p>
				{:else}
					<p id="byocSipUriHint" class="text-muted-foreground text-xs">{m.settings_phonebyoc_sipurihint()}</p>
				{/if}
			</div>

			<div class="space-y-2">
				<Label for="byocSipTransport">{m.settings_phonebyoc_transport()}</Label>
				<Select
					id="byocSipTransport"
					bind:value={sipTransport}
					disabled={isSubmitting}
					options={[
						{ value: 'udp', label: 'UDP' },
						{ value: 'tcp', label: 'TCP' },
						{ value: 'tls', label: 'TLS' }
					]}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_phonebyoc_transporthint()}</p>
			</div>
		</div>

		<!-- Section: auth -->
		<div class="space-y-4 border-t pt-5">
			<div class="flex items-center gap-2">
				<ShieldCheck class="text-muted-foreground h-4 w-4" strokeWidth={1.75} />
				<Label class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
					{m.settings_phonebyoc_sectionauth()}
				</Label>
			</div>

			<div class="grid gap-3 sm:grid-cols-2">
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
		</div>

		<!-- Section: routing prefs -->
		<div class="space-y-4 border-t pt-5">
			<Label class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
				{m.settings_phonebyoc_sectionprefs()}
			</Label>

			<div class="space-y-2">
				<Label for="byocAssistantId">{m.settings_inboundassistant()}</Label>
				<Select
					id="byocAssistantId"
					bind:value={assistantId}
					disabled={isSubmitting}
					placeholder={m.settings_noassistant()}
					options={[
						{ value: '', label: m.settings_noassistant() },
						...assistants.map((a) => ({ value: a.id, label: a.name }))
					]}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_inboundassistanthint()}</p>
			</div>

			<div class="space-y-2">
				<Label for="byocFriendlyName">{m.settings_friendlyname()}</Label>
				<Input
					id="byocFriendlyName"
					bind:value={friendlyName}
					placeholder={m.settings_friendlynameplaceholder()}
					disabled={isSubmitting}
				/>
			</div>

			<div class="flex items-center justify-between gap-3">
				<div>
					<span class="text-sm font-medium">{m.settings_phonebyoc_registerrequired()}</span>
					<p class="text-muted-foreground text-xs">{m.settings_phonebyoc_registerrequiredhint()}</p>
				</div>
				<Switch bind:checked={registerRequired} disabled={isSubmitting} />
			</div>
		</div>

		<!-- Advanced (collapsed by default) -->
		<div class="border-t pt-5">
			<button
				type="button"
				class="text-muted-foreground hover:text-foreground flex w-full items-center justify-between text-xs font-semibold tracking-wide uppercase transition-colors"
				onclick={() => (showAdvanced = !showAdvanced)}
				aria-expanded={showAdvanced}
			>
				<span>{m.settings_phonebyoc_advanced()}</span>
				<ChevronDown class="h-4 w-4 transition-transform {showAdvanced ? 'rotate-180' : ''}" strokeWidth={1.75} />
			</button>

			{#if showAdvanced}
				<div class="mt-4 space-y-4">
					<div class="space-y-2">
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

					<!-- Capabilities live in advanced; they default to voice-only and
						 most BYOC customers don't change this. -->
					<div class="space-y-3">
						<Label class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
							{m.settings_capabilities()}
						</Label>
						<div class="flex items-center justify-between">
							<div>
								<span class="text-sm font-medium">{m.settings_voicecalls()}</span>
								<p class="text-muted-foreground text-xs">{m.settings_voicecallshint()}</p>
							</div>
							<Switch bind:checked={voiceEnabled} disabled={isSubmitting} />
						</div>
						<div class="flex items-center justify-between">
							<div>
								<span class="text-sm font-medium">{m.settings_smsmessages()}</span>
								<p class="text-muted-foreground text-xs">{m.settings_smsmessageshint()}</p>
							</div>
							<Switch bind:checked={smsEnabled} disabled={isSubmitting} />
						</div>
					</div>
				</div>
			{/if}
		</div>

		<!-- Footer -->
		<div class="flex justify-end gap-2 border-t pt-4">
			<Button variant="outline" type="button" onclick={handleClose} disabled={isSubmitting}>
				{m.common_cancel()}
			</Button>
			<Button type="submit" disabled={!canSubmit || isSubmitting}>
				{#if isSubmitting}
					<Spinner size="sm" class="mr-2" />
					{m.settings_phonebyoc_connecting()}
				{:else}
					{m.settings_phonebyoc_connect()}
				{/if}
			</Button>
		</div>
	</form>
</Dialog>
