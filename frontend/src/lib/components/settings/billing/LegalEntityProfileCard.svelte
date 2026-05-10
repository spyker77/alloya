<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { ApiValidationError } from '$lib/api/client';
	import { getLegalEntityProfile, requestInvoice, upsertLegalEntityProfile } from '$lib/api/generated';
	import type {
		LegalEntityProfileResponse as LegalEntityProfile,
		LegalEntityProfileStatusEnum as LegalEntityProfileStatus,
		LegalEntityProfileUpsertRequest as LegalEntityProfileUpsert,
		LegalFormEnum as LegalForm
	} from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { toast } from 'svelte-sonner';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Textarea } from '$lib/components/ui/textarea';
	import { cn, getErrorMessage } from '$lib/utils';
	import { LegalForm as LegalFormEnum } from '$lib/constants';
	import { isPaymentRailComingSoon } from '$lib/data/payment-rail-status';

	const wireSoon = isPaymentRailComingSoon('wire');

	interface Props {
		onProfileChange?: (profile: LegalEntityProfile | null) => void;
	}

	let { onProfileChange }: Props = $props();

	const LEGAL_FORMS = Object.values(LegalFormEnum) as readonly LegalForm[];
	function isLegalForm(value: string): value is LegalForm {
		return (LEGAL_FORMS as readonly string[]).includes(value);
	}

	let legalProfile = $state<LegalEntityProfile | null>(null);
	let isLoadingLegalProfile = $state(false);
	let hasLoadedLegalProfile = $state(false);
	let isSavingLegalProfile = $state(false);
	let isRequestingInvoice = $state(false);
	let showRequestInvoiceDialog = $state(false);

	let legalForm = $state<string>('');
	let entityName = $state('');
	let inn = $state('');
	let kpp = $state('');
	let ogrn = $state('');
	let legalAddress = $state('');
	let billingContactEmail = $state('');
	let contactName = $state('');
	let contactPhone = $state('');

	// Per-field validation errors from backend 422 responses. Keyed by the
	// Pydantic field name (matches the form field id).
	let legalFieldErrors = $state<Record<string, string>>({});

	const isOwner = $derived(auth.state.user?.workspace_role === 'owner');
	// ИП (Индивидуальный предприниматель) doesn't have a КПП; ЮЛ always do.
	const isIndividualEntrepreneur = $derived(legalForm === LegalFormEnum.IP);

	const legalFormOptions = $derived([
		{ value: LegalFormEnum.LLC, label: m.settings_legal_form_llc() },
		{ value: LegalFormEnum.IP, label: m.settings_legal_form_ip() },
		{ value: LegalFormEnum.JSC, label: m.settings_legal_form_jsc() },
		{ value: LegalFormEnum.NONPROFIT, label: m.settings_legal_form_nonprofit() }
	]);

	// Only owners can read the legal entity profile endpoint (WorkspaceOwner dep),
	// so skip the load for non-owners to avoid a pointless 403.
	$effect(() => {
		if (isOwner && !hasLoadedLegalProfile && !isLoadingLegalProfile) {
			loadLegalProfile();
		}
	});

	function clearFieldError(field: string) {
		if (legalFieldErrors[field]) {
			const { [field]: _, ...rest } = legalFieldErrors;
			legalFieldErrors = rest;
		}
	}

	async function loadLegalProfile() {
		if (isLoadingLegalProfile) return;
		isLoadingLegalProfile = true;
		try {
			const profile = await getLegalEntityProfile({ throwOnError: true });
			legalProfile = profile;
			onProfileChange?.(profile);
			if (profile) {
				legalForm = profile.legal_form;
				entityName = profile.entity_name;
				inn = profile.inn;
				kpp = profile.kpp ?? '';
				ogrn = profile.ogrn ?? '';
				legalAddress = profile.legal_address;
				billingContactEmail = profile.contact_email;
				contactName = profile.contact_name ?? '';
				contactPhone = profile.contact_phone ?? '';
			}
		} catch (err) {
			console.error('Failed to load legal entity profile:', err);
		} finally {
			isLoadingLegalProfile = false;
			hasLoadedLegalProfile = true;
		}
	}

	function legalStatusLabel(status: LegalEntityProfileStatus): string {
		switch (status) {
			case 'draft':
				return m.settings_legal_status_draft();
			case 'invoice_requested':
				return m.settings_legal_status_invoice_requested();
			case 'invoiced':
				return m.settings_legal_status_invoiced();
			case 'paid':
				return m.settings_legal_status_paid();
		}
	}

	function legalStatusVariant(status: LegalEntityProfileStatus): 'default' | 'secondary' | 'warning' | 'success' {
		switch (status) {
			case 'draft':
				return 'secondary';
			case 'invoice_requested':
				return 'warning';
			case 'invoiced':
				return 'default';
			case 'paid':
				return 'success';
		}
	}

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!isLegalForm(legalForm)) {
			legalFieldErrors = { ...legalFieldErrors, legal_form: m.settings_legal_form_required() };
			return;
		}

		isSavingLegalProfile = true;
		legalFieldErrors = {};
		try {
			const payload: LegalEntityProfileUpsert = {
				legal_form: legalForm,
				entity_name: entityName.trim(),
				inn: inn.trim(),
				// For ИП the backend expects null; drop any stale КПП value the
				// user might have left in the field before switching forms.
				kpp: legalForm === LegalFormEnum.IP ? null : kpp.trim() || null,
				ogrn: ogrn.trim() || null,
				legal_address: legalAddress.trim(),
				contact_email: billingContactEmail.trim(),
				contact_name: contactName.trim() || null,
				contact_phone: contactPhone.trim() || null
			};
			legalProfile = await upsertLegalEntityProfile({ body: payload, throwOnError: true });
			onProfileChange?.(legalProfile);
			toast.success(m.settings_legal_profile_saved());
		} catch (err) {
			if (err instanceof ApiValidationError) {
				legalFieldErrors = err.fieldErrors;
				toast.error(m.settings_legal_profile_save_failed());
			} else {
				toast.error(getErrorMessage(err, m.settings_legal_profile_save_failed()));
			}
		} finally {
			isSavingLegalProfile = false;
		}
	}

	async function confirmRequestInvoice() {
		showRequestInvoiceDialog = false;
		isRequestingInvoice = true;
		try {
			legalProfile = await requestInvoice({ throwOnError: true });
			onProfileChange?.(legalProfile);
			toast.success(m.settings_legal_invoice_request_success());
		} catch (err) {
			toast.error(getErrorMessage(err, m.settings_legal_invoice_request_failed()));
		} finally {
			isRequestingInvoice = false;
		}
	}
</script>

<Card class={wireSoon ? 'opacity-60' : ''} aria-disabled={wireSoon || undefined}>
	<form onsubmit={handleSubmit}>
		<CardHeader>
			<div class="flex flex-wrap items-center gap-2">
				<CardTitle>{m.settings_legal_profile_title()}</CardTitle>
				{#if wireSoon}
					<Badge variant="secondary">{m.integrations_comingsoon()}</Badge>
				{:else if legalProfile}
					<Badge variant={legalStatusVariant(legalProfile.status)}>
						{legalStatusLabel(legalProfile.status)}
					</Badge>
				{/if}
			</div>
			<CardDescription>{m.settings_legal_profile_description()}</CardDescription>
		</CardHeader>
		{#if !wireSoon}
			<CardContent class="space-y-4">
				{#if !isOwner}
					<p class="text-muted-foreground text-sm">{m.settings_legal_requires_owner()}</p>
				{:else if isLoadingLegalProfile}
					<div class="flex items-center justify-center py-12">
						<Spinner size="lg" />
					</div>
				{:else}
					<div class="grid gap-4 md:grid-cols-2">
						<div class="space-y-2 md:col-span-2">
							<Label for="legalForm">{m.settings_legal_form()}</Label>
							<Select
								id="legalForm"
								bind:value={legalForm}
								onchange={() => {
									// Clear errors across fields whose rules depend on
									// legal_form — they'll be re-validated on next submit.
									clearFieldError('legal_form');
									clearFieldError('inn');
									clearFieldError('kpp');
									clearFieldError('ogrn');
								}}
								options={legalFormOptions}
								placeholder={m.settings_legal_form()}
								required
								disabled={isSavingLegalProfile}
							/>
							{#if legalFieldErrors.legal_form}
								<p class="text-destructive text-xs">{legalFieldErrors.legal_form}</p>
							{/if}
						</div>

						<div class="space-y-2 md:col-span-2">
							<Label for="entityName">{m.settings_legal_entity_name()}</Label>
							<Input
								id="entityName"
								type="text"
								placeholder={m.settings_legal_entity_name_placeholder()}
								bind:value={entityName}
								oninput={() => clearFieldError('entity_name')}
								required
								maxlength={500}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.entity_name ? 'true' : undefined}
							/>
							{#if legalFieldErrors.entity_name}
								<p class="text-destructive text-xs">{legalFieldErrors.entity_name}</p>
							{/if}
						</div>

						<div class={cn('space-y-2', isIndividualEntrepreneur && 'md:col-span-2')}>
							<Label for="inn">{m.settings_legal_inn()}</Label>
							<Input
								id="inn"
								type="text"
								inputmode="numeric"
								placeholder={isIndividualEntrepreneur ? '123456789012' : '7712345678'}
								bind:value={inn}
								oninput={() => clearFieldError('inn')}
								required
								maxlength={12}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.inn ? 'true' : undefined}
							/>
							<p class="text-muted-foreground text-xs">
								{isIndividualEntrepreneur ? m.settings_legal_inn_hint_ip() : m.settings_legal_inn_hint_yul()}
							</p>
							{#if legalFieldErrors.inn}
								<p class="text-destructive text-xs">{legalFieldErrors.inn}</p>
							{/if}
						</div>

						{#if !isIndividualEntrepreneur}
							<div class="space-y-2">
								<Label for="kpp">{m.settings_legal_kpp()}</Label>
								<Input
									id="kpp"
									type="text"
									inputmode="numeric"
									placeholder="770101001"
									bind:value={kpp}
									oninput={() => clearFieldError('kpp')}
									required
									maxlength={9}
									disabled={isSavingLegalProfile}
									aria-invalid={legalFieldErrors.kpp ? 'true' : undefined}
								/>
								<p class="text-muted-foreground text-xs">{m.settings_legal_kpp_hint()}</p>
								{#if legalFieldErrors.kpp}
									<p class="text-destructive text-xs">{legalFieldErrors.kpp}</p>
								{/if}
							</div>
						{/if}

						<div class="space-y-2 md:col-span-2">
							<Label for="ogrn">{m.settings_legal_ogrn()}</Label>
							<Input
								id="ogrn"
								type="text"
								inputmode="numeric"
								placeholder={isIndividualEntrepreneur ? '123456789012345' : '1234567890123'}
								bind:value={ogrn}
								oninput={() => clearFieldError('ogrn')}
								maxlength={15}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.ogrn ? 'true' : undefined}
							/>
							<p class="text-muted-foreground text-xs">
								{isIndividualEntrepreneur ? m.settings_legal_ogrn_hint_ip() : m.settings_legal_ogrn_hint_yul()}
							</p>
							{#if legalFieldErrors.ogrn}
								<p class="text-destructive text-xs">{legalFieldErrors.ogrn}</p>
							{/if}
						</div>

						<div class="space-y-2 md:col-span-2">
							<Label for="legalAddress">{m.settings_legal_address()}</Label>
							<Textarea
								id="legalAddress"
								placeholder={m.settings_legal_address_placeholder()}
								bind:value={legalAddress}
								oninput={() => clearFieldError('legal_address')}
								required
								rows={2}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.legal_address ? 'true' : undefined}
							/>
							{#if legalFieldErrors.legal_address}
								<p class="text-destructive text-xs">{legalFieldErrors.legal_address}</p>
							{/if}
						</div>

						<div class="space-y-2">
							<Label for="billingContactEmail">{m.settings_legal_contact_email()}</Label>
							<EmailInput
								id="billingContactEmail"
								autocomplete="email"
								placeholder={m.settings_legal_contact_email_placeholder()}
								bind:value={billingContactEmail}
								oninput={() => clearFieldError('contact_email')}
								required
								maxlength={255}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.contact_email ? 'true' : undefined}
							/>
							{#if legalFieldErrors.contact_email}
								<p class="text-destructive text-xs">{legalFieldErrors.contact_email}</p>
							{/if}
						</div>

						<div class="space-y-2">
							<Label for="contactPhone">{m.settings_legal_contact_phone()}</Label>
							<PhoneInput
								id="contactPhone"
								placeholder={m.common_phone_placeholder()}
								bind:value={contactPhone}
								oninput={() => clearFieldError('contact_phone')}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.contact_phone ? 'true' : undefined}
							/>
							{#if legalFieldErrors.contact_phone}
								<p class="text-destructive text-xs">{legalFieldErrors.contact_phone}</p>
							{/if}
						</div>

						<div class="space-y-2 md:col-span-2">
							<Label for="contactName">{m.settings_legal_contact_name()}</Label>
							<Input
								id="contactName"
								type="text"
								placeholder={m.settings_legal_contact_name_placeholder()}
								bind:value={contactName}
								oninput={() => clearFieldError('contact_name')}
								maxlength={255}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.contact_name ? 'true' : undefined}
							/>
							{#if legalFieldErrors.contact_name}
								<p class="text-destructive text-xs">{legalFieldErrors.contact_name}</p>
							{/if}
						</div>
					</div>
				{/if}
			</CardContent>
		{/if}
		{#if !wireSoon && isOwner && !isLoadingLegalProfile}
			<CardFooter class="flex flex-wrap gap-3">
				<Button type="submit" disabled={isSavingLegalProfile}>
					{#if isSavingLegalProfile}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.common_save()}
				</Button>
				<Button
					type="button"
					variant="outline"
					disabled={!legalProfile || isRequestingInvoice || isSavingLegalProfile}
					onclick={() => (showRequestInvoiceDialog = true)}
				>
					{#if isRequestingInvoice}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.settings_legal_request_invoice()}
				</Button>
			</CardFooter>
		{/if}
	</form>
</Card>

<ConfirmDialog
	bind:open={showRequestInvoiceDialog}
	title={m.settings_legal_request_invoice()}
	description={m.settings_legal_invoice_request_confirm()}
	confirmVariant="default"
	loading={isRequestingInvoice}
	onConfirm={confirmRequestInvoice}
/>
