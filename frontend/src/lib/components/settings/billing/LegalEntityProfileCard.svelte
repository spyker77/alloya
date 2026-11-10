<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { LegalEntityProfileStatus, WorkspaceRole } from '#lib/constants.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { ApiValidationError } from '#lib/api/client.js';
	import { getLegalEntityProfile, legalEntityLookup, upsertLegalEntityProfile } from '#lib/api/generated/index.js';
	import type {
		CountryCodeEnum,
		LegalEntityProfileResponse as LegalEntityProfile,
		LegalEntityProfileUpsertRequest as LegalEntityProfileUpsert,
		LegalFormEnum as LegalForm
	} from '#lib/api/generated/index.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { toast } from 'svelte-sonner';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import {
		Card,
		CardContent,
		CardDescription,
		CardFooter,
		CardHeader,
		CardTitle
	} from '#lib/components/ui/card/index.js';
	import RequestInvoiceDialog from './RequestInvoiceDialog.svelte';
	import SbpPaymentDialog from './SbpPaymentDialog.svelte';
	import { Download, FileText, Zap } from '@lucide/svelte';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { cn, getErrorMessage } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { REGION } from '#lib/region.js';
	import { LEGAL_FORMS_BY_COUNTRY, isIndividualLegalForm } from '#lib/data/legal-forms.js';
	import { legalFormLabel } from '#lib/i18n/lookups-dashboard.js';

	interface Props {
		canSubscribe: boolean;
		onProfileChange?: (profile: LegalEntityProfile | null) => void;
		onBillingChanged?: () => Promise<void> | void;
	}

	let { canSubscribe, onProfileChange, onBillingChanged }: Props = $props();

	const country = REGION.COUNTRY_CODE as CountryCodeEnum;
	const isRuProfile = country === 'RU';
	const countryLegalForms = LEGAL_FORMS_BY_COUNTRY[country] ?? LEGAL_FORMS_BY_COUNTRY.RU;

	function isLegalForm(value: string): value is LegalForm {
		return (countryLegalForms as readonly string[]).includes(value);
	}

	let legalProfile = $state<LegalEntityProfile | null>(null);
	let isLoadingLegalProfile = $state(false);
	let hasLoadedLegalProfile = $state(false);
	let showRequestInvoiceDialog = $state(false);
	let showSbpPaymentDialog = $state(false);
	let isLookingUpInn = $state(false);
	let lastLookedUpInn = $state('');

	const isPaid = $derived(legalProfile?.status === LegalEntityProfileStatus.PAID);
	const isInvoiced = $derived(legalProfile?.status === LegalEntityProfileStatus.INVOICED);

	let legalForm = $state<string>('');
	let entityName = $state('');
	let taxId = $state('');
	let kpp = $state('');
	let ogrn = $state('');
	let legalAddress = $state('');
	let billingContactEmail = $state('');
	let contactName = $state('');
	let contactPhone = $state('');

	let legalFieldErrors = $state<Record<string, string>>({});

	const isOwner = $derived(auth.activeRole === WorkspaceRole.OWNER);
	const isIndividualEntrepreneur = $derived(isIndividualLegalForm(legalForm));

	const taxIdLabel = $derived(
		country === 'BY'
			? m.settings_legal_tax_id_label_unp()
			: country === 'KZ'
				? isIndividualEntrepreneur
					? m.settings_legal_tax_id_label_iin()
					: m.settings_legal_tax_id_label_bin()
				: m.settings_legal_tax_id_label_inn()
	);
	const taxIdPlaceholder = $derived(
		country === 'BY' ? '123456789' : isRuProfile && !isIndividualEntrepreneur ? '7712345678' : '123456789012'
	);

	const legalFormOptions = $derived(countryLegalForms.map((form) => ({ value: form, label: legalFormLabel(form) })));

	const taxIdHint = $derived(
		isLookingUpInn
			? m.settings_legal_inn_lookup_in_progress()
			: isRuProfile
				? isIndividualEntrepreneur
					? m.settings_legal_inn_hint_ip()
					: m.settings_legal_inn_hint_yul()
				: ''
	);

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

	async function autofillFromInn() {
		const cleaned = taxId.trim();
		if (!/^(\d{10}|\d{12})$/.test(cleaned)) return;
		if (cleaned === lastLookedUpInn) return;
		if (isLookingUpInn) return;
		lastLookedUpInn = cleaned;
		isLookingUpInn = true;
		try {
			const result = await legalEntityLookup({ body: { inn: cleaned }, throwOnError: true });
			if (!result.found) return;
			if (!entityName && result.entity_name) entityName = result.entity_name;
			if (!legalForm && result.legal_form) legalForm = result.legal_form;
			if (!kpp && result.kpp) kpp = result.kpp;
			if (!ogrn && result.ogrn) ogrn = result.ogrn;
			if (!legalAddress && result.legal_address) legalAddress = result.legal_address;
			if (result.state_status && result.state_status !== 'ACTIVE') {
				toast.warning(m.settings_legal_inn_lookup_inactive());
			} else {
				toast.success(m.settings_legal_inn_lookup_success());
			}
		} catch (err) {
			console.warn('INN lookup failed:', err);
		} finally {
			isLookingUpInn = false;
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
				taxId = profile.tax_id ?? '';
				kpp = profile.kpp ?? '';
				ogrn = profile.ogrn ?? '';
				legalAddress = profile.legal_address;
				billingContactEmail = profile.contact_email;
				contactName = profile.contact_name ?? '';
				contactPhone = profile.contact_phone ?? '';
			}
		} catch (err) {
			console.error('Failed to load legal entity profile:', err);
			toast.error(getErrorMessage(err, m.settings_legal_profile_load_failed()));
		} finally {
			hasLoadedLegalProfile = true;
			isLoadingLegalProfile = false;
		}
	}

	function legalStatusLabel(status: LegalEntityProfileStatus): string {
		switch (status) {
			case LegalEntityProfileStatus.DRAFT:
				return m.settings_legal_status_draft();
			case LegalEntityProfileStatus.INVOICE_REQUESTED:
				return m.settings_legal_status_invoice_requested();
			case LegalEntityProfileStatus.INVOICED:
				return m.settings_legal_status_invoiced();
			case LegalEntityProfileStatus.PAID:
				return m.settings_legal_status_paid();
			default:
				return m.settings_legal_status_unknown();
		}
	}

	function legalStatusVariant(status: LegalEntityProfileStatus): 'default' | 'secondary' | 'warning' | 'success' {
		switch (status) {
			case LegalEntityProfileStatus.DRAFT:
				return 'secondary';
			case LegalEntityProfileStatus.INVOICE_REQUESTED:
				return 'warning';
			case LegalEntityProfileStatus.INVOICED:
				return 'default';
			case LegalEntityProfileStatus.PAID:
				return 'success';
			default:
				return 'secondary';
		}
	}

	const legalProfileSave = createResource(
		async () => {
			const payload: LegalEntityProfileUpsert = {
				legal_form: legalForm as LegalForm,
				entity_name: entityName.trim(),
				tax_id: taxId.trim(),
				kpp: isRuProfile && !isIndividualEntrepreneur ? kpp.trim() || null : null,
				ogrn: isRuProfile ? ogrn.trim() || null : null,
				legal_address: legalAddress.trim(),
				contact_email: billingContactEmail.trim(),
				contact_name: contactName.trim() || null,
				contact_phone: contactPhone.trim() || null
			};
			legalProfile = await upsertLegalEntityProfile({ body: payload, throwOnError: true });
			onProfileChange?.(legalProfile);
			toast.success(m.settings_legal_profile_saved());
		},
		{
			onError: (err) => {
				if (err instanceof ApiValidationError) {
					legalFieldErrors = err.fieldErrors;
					toast.error(m.settings_legal_profile_save_failed());
					return m.settings_legal_profile_save_failed();
				}
				const message = getErrorMessage(err, m.settings_legal_profile_save_failed());
				toast.error(message);
				return message;
			}
		}
	);

	function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!isLegalForm(legalForm)) {
			legalFieldErrors = { ...legalFieldErrors, legal_form: m.settings_legal_form_required() };
			return;
		}
		legalFieldErrors = {};
		void legalProfileSave.run();
	}

	function handleInvoiceIssued(profile: LegalEntityProfile) {
		legalProfile = profile;
		onProfileChange?.(profile);
	}
</script>

<Card data-testid="legal-entity-profile-card">
	<form onsubmit={handleSubmit}>
		<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
			<div class="space-y-1.5">
				<div class="flex flex-wrap items-center gap-2">
					<CardTitle>{m.settings_legal_profile_title()}</CardTitle>
					{#if legalProfile}
						<Badge variant={legalStatusVariant(legalProfile.status)}>
							{legalStatusLabel(legalProfile.status)}
						</Badge>
					{/if}
				</div>
				<CardDescription>{m.settings_legal_profile_description()}</CardDescription>
			</div>
			{#if isOwner && isRuProfile && canSubscribe}
				<div class="flex flex-wrap gap-2">
					<Button
						type="button"
						variant="outline"
						disabled={!legalProfile || legalProfileSave.isLoading}
						onclick={() => (showRequestInvoiceDialog = true)}
					>
						<FileText class="mr-2 h-4 w-4" aria-hidden="true" />
						{m.settings_legal_request_invoice()}
					</Button>
					<Button type="button" disabled={legalProfileSave.isLoading} onclick={() => (showSbpPaymentDialog = true)}>
						<Zap class="mr-2 h-4 w-4" aria-hidden="true" />
						{m.settings_sbp_button_label()}
					</Button>
				</div>
			{/if}
		</CardHeader>
		<CardContent class="space-y-4">
			{#if !isOwner}
				<p class="text-muted-foreground text-sm">{m.settings_legal_requires_owner()}</p>
			{:else if isLoadingLegalProfile}
				<div class="flex items-center justify-center py-12">
					<Spinner size="lg" />
				</div>
			{:else}
				<div class="grid gap-4 @2xl:grid-cols-2">
					<Field class="@2xl:col-span-2" label={m.settings_legal_form()} required error={legalFieldErrors.legal_form}>
						{#snippet control(props)}
							<Select
								{...props}
								bind:value={legalForm}
								onchange={() => {
									clearFieldError('legal_form');
									clearFieldError('tax_id');
									clearFieldError('kpp');
									clearFieldError('ogrn');
								}}
								options={legalFormOptions}
								placeholder={m.settings_legal_form()}
								disabled={legalProfileSave.isLoading}
							/>
						{/snippet}
					</Field>

					<Field
						class="@2xl:col-span-2"
						label={m.settings_legal_entity_name()}
						required
						error={legalFieldErrors.entity_name}
					>
						{#snippet control(props)}
							<Input
								{...props}
								type="text"
								placeholder={m.settings_legal_entity_name_placeholder()}
								bind:value={entityName}
								oninput={() => clearFieldError('entity_name')}
								maxlength={500}
								disabled={legalProfileSave.isLoading}
							/>
						{/snippet}
					</Field>

					<Field
						class={cn((isIndividualEntrepreneur || !isRuProfile) && '@2xl:col-span-2')}
						label={taxIdLabel}
						required
						error={legalFieldErrors.tax_id}
						hint={taxIdHint}
					>
						{#snippet control(props)}
							<Input
								{...props}
								type="text"
								inputmode="numeric"
								placeholder={taxIdPlaceholder}
								bind:value={taxId}
								oninput={() => clearFieldError('tax_id')}
								onblur={() => isRuProfile && void autofillFromInn()}
								maxlength={20}
								disabled={legalProfileSave.isLoading || isLookingUpInn}
							/>
						{/snippet}
					</Field>

					{#if isRuProfile && !isIndividualEntrepreneur}
						<Field
							label={m.settings_legal_kpp()}
							required
							error={legalFieldErrors.kpp}
							hint={m.settings_legal_kpp_hint()}
						>
							{#snippet control(props)}
								<Input
									{...props}
									type="text"
									inputmode="numeric"
									placeholder="770101001"
									bind:value={kpp}
									oninput={() => clearFieldError('kpp')}
									maxlength={9}
									disabled={legalProfileSave.isLoading}
								/>
							{/snippet}
						</Field>
					{/if}

					{#if isRuProfile}
						<Field
							class="@2xl:col-span-2"
							label={m.settings_legal_ogrn()}
							error={legalFieldErrors.ogrn}
							hint={isIndividualEntrepreneur ? m.settings_legal_ogrn_hint_ip() : m.settings_legal_ogrn_hint_yul()}
						>
							{#snippet control(props)}
								<Input
									{...props}
									type="text"
									inputmode="numeric"
									placeholder={isIndividualEntrepreneur ? '123456789012345' : '1234567890123'}
									bind:value={ogrn}
									oninput={() => clearFieldError('ogrn')}
									maxlength={15}
									disabled={legalProfileSave.isLoading}
								/>
							{/snippet}
						</Field>
					{/if}

					<Field
						class="@2xl:col-span-2"
						label={m.settings_legal_address()}
						required
						error={legalFieldErrors.legal_address}
					>
						{#snippet control(props)}
							<Textarea
								{...props}
								placeholder={m.settings_legal_address_placeholder()}
								bind:value={legalAddress}
								oninput={() => clearFieldError('legal_address')}
								rows={2}
								disabled={legalProfileSave.isLoading}
							/>
						{/snippet}
					</Field>

					<Field label={m.settings_legal_contact_email()} required error={legalFieldErrors.contact_email}>
						{#snippet control(props)}
							<EmailInput
								{...props}
								autocomplete="email"
								placeholder={m.settings_legal_contact_email_placeholder()}
								bind:value={billingContactEmail}
								oninput={() => clearFieldError('contact_email')}
								maxlength={255}
								disabled={legalProfileSave.isLoading}
							/>
						{/snippet}
					</Field>

					<Field label={m.settings_legal_contact_phone()} error={legalFieldErrors.contact_phone}>
						{#snippet control(props)}
							<PhoneInput
								{...props}
								placeholder={m.common_phone_placeholder()}
								bind:value={contactPhone}
								oninput={() => clearFieldError('contact_phone')}
								disabled={legalProfileSave.isLoading}
							/>
						{/snippet}
					</Field>

					<Field class="@2xl:col-span-2" label={m.settings_legal_contact_name()} error={legalFieldErrors.contact_name}>
						{#snippet control(props)}
							<Input
								{...props}
								type="text"
								placeholder={m.settings_legal_contact_name_placeholder()}
								bind:value={contactName}
								oninput={() => clearFieldError('contact_name')}
								maxlength={255}
								disabled={legalProfileSave.isLoading}
							/>
						{/snippet}
					</Field>
				</div>
			{/if}
		</CardContent>
		{#if isOwner && !isLoadingLegalProfile}
			{#if legalProfile && legalProfile.invoice_number && (isInvoiced || isPaid)}
				<CardContent>
					<div
						class={cn(
							'rounded-lg border p-3 text-sm',
							isPaid ? 'border-success/30 bg-success/5' : 'border-primary/30 bg-primary/5'
						)}
					>
						<div class="text-muted-foreground text-xs">{m.settings_legal_invoice_number_label()}</div>
						<div class="text-foreground font-semibold tabular-nums">№ {legalProfile.invoice_number}</div>
						<div class="text-muted-foreground mt-2 text-xs">
							{isPaid ? m.settings_legal_invoice_paid_message() : m.settings_legal_invoice_pending_message()}
						</div>
						{#if legalProfile.invoice_pdf_url}
							<a
								href={legalProfile.invoice_pdf_url}
								target="_blank"
								rel="noopener noreferrer"
								class="text-primary hover:text-primary/80 mt-3 inline-flex items-center gap-1 text-xs font-medium underline-offset-2 hover:underline pointer-coarse:min-h-11"
							>
								{m.settings_legal_invoice_download_pdf()}
								<Download class="h-3 w-3" />
							</a>
						{/if}
					</div>
				</CardContent>
			{/if}
			<CardFooter>
				<ActionGroup layout="stack">
					<Button type="submit" loading={legalProfileSave.isLoading}>
						{m.common_save()}
					</Button>
				</ActionGroup>
			</CardFooter>
		{/if}
	</form>
</Card>

<RequestInvoiceDialog bind:open={showRequestInvoiceDialog} onIssued={handleInvoiceIssued} />
<SbpPaymentDialog bind:open={showSbpPaymentDialog} onClosed={onBillingChanged} />
