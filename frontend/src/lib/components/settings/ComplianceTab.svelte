<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { eraseDataByPhone, exportDataByPhone } from '#lib/api/generated/index.js';
	import type {
		ExportResponse as ComplianceExportResponse,
		ErasureResponse as ComplianceErasureResponse
	} from '#lib/api/generated/index.js';
	import { downloadJson, formatDateISO, getErrorMessage, isValidE164 } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Download, Search, Trash2 } from '@lucide/svelte';

	let phoneNumber = $state('');
	let phoneError = $state('');
	let exportResult = $state<ComplianceExportResponse | null>(null);
	let erasureResult = $state<ComplianceErasureResponse | null>(null);
	let showEraseDialog = $state(false);
	let eraseConfirmPhone = $state('');

	function validatePhone(): boolean {
		phoneError = '';
		if (!phoneNumber.trim()) return false;
		if (!isValidE164(phoneNumber.trim())) {
			phoneError = m.calls_form_phonenumberinvalid();
			return false;
		}
		return true;
	}

	async function readPhoneData(signal: AbortSignal) {
		const result = await exportDataByPhone({ query: { phone_number: phoneNumber.trim() }, signal, throwOnError: true });
		if (signal.aborted) return;
		if (result.phone_number === phoneNumber.trim()) {
			exportResult = result;
			erasureResult = null;
		}
		if (result.total_calls === 0) toast.info(m.settings_compliance_nodatafound());
		return result;
	}

	const exportAction = createResource(
		async (signal) => {
			const result = await readPhoneData(signal);
			if (!result || result.total_calls === 0) return;
			downloadJson(`data-export-${result.phone_number.replace(/\+/g, '')}-${formatDateISO(new Date())}.json`, result);
			toast.success(m.settings_compliance_exportcomplete({ count: result.total_calls }));
		},
		{ onError: (err) => getErrorMessage(err, m.settings_compliance_exporterror()) }
	);

	const searchAction = createResource(
		async (signal) => {
			await readPhoneData(signal);
		},
		{ onError: (err) => getErrorMessage(err, m.settings_compliance_searcherror()) }
	);

	const eraseAction = createResource(
		async () => {
			const result = await eraseDataByPhone({ body: { phone_number: phoneNumber.trim() }, throwOnError: true });
			exportResult = null;
			erasureResult = result;
			showEraseDialog = false;
			toast.success(m.settings_compliance_erasecomplete({ count: result.calls_deleted }));
		},
		{ onError: (err) => getErrorMessage(err, m.settings_compliance_eraseerror()) }
	);
	const canRead = $derived(Boolean(phoneNumber.trim()) && !eraseAction.isLoading);
	const canErase = $derived(Boolean(phoneNumber.trim()) && !searchAction.isLoading && !exportAction.isLoading);

	const surfaceErr = (msg: string) => {
		if (msg) toast.error(msg);
	};
	$effect(() => surfaceErr(exportAction.error));
	$effect(() => surfaceErr(searchAction.error));
	$effect(() => surfaceErr(eraseAction.error));

	async function handleExport() {
		if (!validatePhone()) return;
		await exportAction.run();
	}

	function handleEraseRequest() {
		if (!validatePhone()) return;
		eraseConfirmPhone = '';
		showEraseDialog = true;
	}

	async function confirmErase() {
		if (!canErase || eraseConfirmPhone !== phoneNumber.trim()) return;
		erasureResult = null;
		await eraseAction.run();
	}

	async function handleSearch() {
		if (!validatePhone()) return;
		await searchAction.run();
	}
</script>

<div class="space-y-6">
	<Card>
		<CardHeader>
			<CardTitle>{m.settings_compliance_title()}</CardTitle>
			<CardDescription>{m.settings_compliance_description()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="space-y-4">
				<Field label={m.settings_compliance_phonelabel()} error={phoneError} hint={m.settings_compliance_phonehelp()}>
					{#snippet control(props)}
						<div class="flex gap-2">
							<PhoneInput
								{...props}
								placeholder={m.common_phone_placeholder()}
								bind:value={phoneNumber}
								oninput={() => (phoneError = '')}
								wrapperClass="flex-1"
							/>
							<Button variant="outline" onclick={handleSearch} loading={searchAction.isLoading} disabled={!canRead}>
								{#if !searchAction.isLoading}<Search class="size-4" aria-hidden="true" />{/if}
								{m.settings_compliance_search()}
							</Button>
						</div>
					{/snippet}
				</Field>

				{#if exportResult && exportResult.phone_number === phoneNumber}
					<Alert variant="neutral">
						<div class="text-sm font-medium">
							{m.settings_compliance_searchresult({
								count: exportResult.total_calls,
								phone: exportResult.phone_number
							})}
						</div>
					</Alert>
				{/if}
			</div>
		</CardContent>
	</Card>

	<Card>
		<CardHeader>
			<CardTitle>{m.settings_compliance_actions()}</CardTitle>
			<CardDescription>{m.settings_compliance_actionsdesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 @xl:grid-cols-2">
				<div class="bg-muted/30 space-y-3 rounded-xl p-4">
					<div class="flex items-center gap-2">
						<Download class="text-primary h-5 w-5" />
						<h4 class="font-medium">{m.settings_compliance_exporttitle()}</h4>
					</div>
					<p class="text-muted-foreground text-sm">{m.settings_compliance_exportdesc()}</p>
					<Button
						variant="outline"
						onclick={handleExport}
						loading={exportAction.isLoading}
						disabled={!canRead}
						class="w-full"
					>
						{m.settings_compliance_exportbutton()}
					</Button>
				</div>

				<div class="bg-error-muted/40 space-y-3 rounded-xl p-4">
					<div class="flex items-center gap-2">
						<Trash2 class="text-error-700 h-5 w-5" />
						<h4 class="font-medium">{m.settings_compliance_erasetitle()}</h4>
					</div>
					<p class="text-muted-foreground text-sm">{m.settings_compliance_erasedesc()}</p>
					<Button
						variant="destructive"
						onclick={handleEraseRequest}
						loading={eraseAction.isLoading}
						disabled={!canErase}
						class="w-full"
					>
						{m.settings_compliance_erasebutton()}
					</Button>
				</div>
			</div>

			{#if erasureResult && erasureResult.phone_number === phoneNumber}
				<div class="mt-4">
					<Alert variant="success">
						<div class="text-sm font-medium">{m.settings_compliance_eraseresult()}</div>
						<ul class="text-success-700/80 mt-2 space-y-1 text-sm">
							<li>{m.settings_compliance_callsdeleted({ count: erasureResult.calls_deleted })}</li>
							<li>{m.settings_compliance_recordingsdeleted({ count: erasureResult.recordings_deleted })}</li>
							{#if erasureResult.recordings_deferred > 0}
								<li>{m.settings_compliance_recordingsdeferred({ count: erasureResult.recordings_deferred })}</li>
							{/if}
							<li>{m.settings_compliance_campaignsscrubbed({ count: erasureResult.campaigns_scrubbed })}</li>
						</ul>
					</Alert>
				</div>
			{/if}
		</CardContent>
	</Card>
</div>

<Dialog
	open={showEraseDialog}
	title={m.settings_compliance_eraseconfirmtitle()}
	onOpenChange={(open) => {
		if (!open) showEraseDialog = false;
	}}
>
	<p class="text-muted-foreground text-sm">{m.settings_compliance_eraseconfirmdesc({ phone: phoneNumber })}</p>
	<Field label={m.settings_compliance_eraseconfirmlabel({ phone: phoneNumber })} class="mt-4">
		{#snippet control(props)}
			<Input {...props} bind:value={eraseConfirmPhone} placeholder={phoneNumber} />
		{/snippet}
	</Field>
	{#snippet footer()}
		<Button
			variant="destructive"
			onclick={confirmErase}
			loading={eraseAction.isLoading}
			disabled={!canErase || eraseConfirmPhone !== phoneNumber.trim()}
		>
			{m.settings_compliance_confirmerase()}
		</Button>
		<Button variant="outline" onclick={() => (showEraseDialog = false)}>
			{m.common_cancel()}
		</Button>
	{/snippet}
</Dialog>
