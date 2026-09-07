<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import { PhoneNumberSource, PhoneNumberStatus } from '$lib/constants';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import {
		deletePhoneNumber,
		getPhoneNumber,
		listAssistants,
		listPhoneNumbers,
		retryByocSip,
		rotateSipPassword,
		testPhoneNumber,
		updatePhoneNumber
	} from '$lib/api/generated';
	import type {
		PhoneNumberResponse as PhoneNumber,
		PhoneNumberUpdate,
		AssistantResponse as Assistant,
		CallSignatureResponse
	} from '$lib/api/generated';
	import CallSignatureCard from './CallSignatureCard.svelte';
	import { collectPaged } from '$lib/utils/paginate';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { onMount, untrack } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { RowActions } from '$lib/components/ui/row-actions';
	import { Button } from '$lib/components/ui/button';
	import { CopyButton } from '$lib/components/ui/copy-button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent } from '$lib/components/ui/card';
	import { StatCard } from '$lib/components/ui/stat-card';
	import { SkeletonRows } from '$lib/components/ui/skeleton';
	import {
		SortableTableHead,
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow
	} from '$lib/components/ui/table';
	import { Dialog } from '$lib/components/ui/dialog';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import {
		CircleCheck,
		Hash,
		TriangleAlert,
		Cable,
		KeyRound,
		Phone,
		PhoneForwarded,
		Radio,
		RefreshCw,
		RotateCcw,
		Pencil,
		Trash2
	} from '@lucide/svelte';
	import {
		applySortDirection,
		formatCostMinor,
		formatDate,
		getErrorMessage,
		toggleSort,
		type SortDirection
	} from '$lib/utils';
	import { REGION } from '$lib/region';
	import { createResource } from '$lib/utils/resource.svelte';
	import { LoadError } from '$lib/components/ui/load-error';
	import AddNumberWizard from './AddNumberWizard.svelte';
	import ForwardingInstructionsDialog from './ForwardingInstructionsDialog.svelte';
	import PhoneStatusBadge from './PhoneStatusBadge.svelte';
	import { canRetest, diagnosticReason, isTransitioning, originatingRentedNumber, sourceLabel } from './helpers';

	interface Props {
		showAddWizard?: boolean;
		initialPhoneNumbers?: PhoneNumber[];
		initialAssistants?: Assistant[];
		initialSignature?: CallSignatureResponse | null;
	}

	let {
		showAddWizard = $bindable(false),
		initialPhoneNumbers,
		initialAssistants,
		initialSignature = null
	}: Props = $props();

	let phoneNumbers = $state<PhoneNumber[]>([]);

	const activeCount = $derived(phoneNumbers.filter((p) => p.status === PhoneNumberStatus.ACTIVE).length);
	const unassignedCount = $derived(phoneNumbers.filter((p) => !p.assistant_id).length);

	let signature = $state<CallSignatureResponse | null>(null);
	const signatureNumber = $derived(originatingRentedNumber(phoneNumbers));
	const hasByocNumber = $derived(phoneNumbers.some((p) => p.source === PhoneNumberSource.BYOC_SIP));

	let wizardStep = $state<'goal' | 'sip'>('goal');

	function connectOwnNumber() {
		wizardStep = 'sip';
		showAddWizard = true;
	}

	type PhoneSortColumn = 'number' | 'source' | 'assistant' | 'status';
	let phoneSortColumn = $state<PhoneSortColumn | null>(null);
	let phoneSortDirection = $state<SortDirection>('asc');

	function handlePhoneSort(column: PhoneSortColumn) {
		const result = toggleSort(phoneSortColumn, phoneSortDirection, column);
		phoneSortColumn = result.column;
		phoneSortDirection = result.direction;
	}

	const sortedPhoneNumbers = $derived.by(() => {
		if (!phoneSortColumn) return phoneNumbers;
		return [...phoneNumbers].sort((a, b) => {
			let comparison = 0;
			switch (phoneSortColumn) {
				case 'number':
					comparison = (a.marketed_number ?? a.phone_number).localeCompare(b.marketed_number ?? b.phone_number);
					break;
				case 'source':
					comparison = a.source.localeCompare(b.source);
					break;
				case 'assistant':
					comparison = getAssistantName(a.assistant_id).localeCompare(getAssistantName(b.assistant_id));
					break;
				case 'status':
					comparison = a.status.localeCompare(b.status);
					break;
			}
			return applySortDirection(comparison, phoneSortDirection);
		});
	});
	let assistants = $state<Assistant[]>([]);

	$effect.pre(() => {
		if (initialPhoneNumbers) phoneNumbers = initialPhoneNumbers;
		if (initialAssistants) assistants = initialAssistants;
		signature = initialSignature;
	});

	let forwardingInstructionsFor = $state<PhoneNumber | null>(null);

	let showEditPhoneNumber = $state(false);
	let editingPhoneNumber = $state<PhoneNumber | null>(null);
	let newPhoneFriendlyName = $state('');
	let newPhoneAssistantId = $state<string>('');
	let isDeletingPhoneNumber = $state<string | null>(null);
	let showDeletePhoneConfirm = $state<string | null>(null);
	let testingPhoneIds = $state<Set<string>>(new Set());
	let retryingPhoneIds = $state<Set<string>>(new Set());

	let showRotatePasswordFor = $state<PhoneNumber | null>(null);
	let rotatePasswordValue = $state('');

	const phonesLoad = createResource(
		async () => {
			const [phoneData, assistantsData] = await Promise.all([
				collectPaged((p, ps) => listPhoneNumbers({ query: { page: p, page_size: ps }, throwOnError: true })),
				collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
			]);
			phoneNumbers = phoneData;
			assistants = assistantsData;
		},
		{ immediate: untrack(() => initialPhoneNumbers === undefined), onError: () => m.errors_loadingdata(), toast: true }
	);

	onMount(() => {
		const off = liveWebSocket.on('phone_status_changed', (event) => {
			phoneNumbers = phoneNumbers.map((p) =>
				p.id === event.phone_id ? { ...p, status: event.status as PhoneNumber['status'] } : p
			);
		});
		return off;
	});

	function resetPhoneNumberForm() {
		newPhoneFriendlyName = '';
		newPhoneAssistantId = '';
	}

	function handleWizardAttached(phone: PhoneNumber) {
		phoneNumbers = [phone, ...phoneNumbers];
		showAddWizard = false;
		wizardStep = 'goal';
		if (phone.source === PhoneNumberSource.BYOC_FORWARDING) {
			forwardingInstructionsFor = phone;
		} else if (phone.source === PhoneNumberSource.BYOC_SIP) {
			if (phone.status === PhoneNumberStatus.ACTIVE) {
				toast.success(m.toasts_sipattached());
			} else if (phone.status === PhoneNumberStatus.FAILED) {
				toast.error(diagnosticReason(phone) ?? m.toasts_sipattachfailed_title());
			} else {
				toast.info(m.toasts_sipattached_pending());
			}
		} else {
			toast.success(m.toasts_phonenumberrented());
		}
	}

	function openEditPhoneNumber(phone: PhoneNumber) {
		editingPhoneNumber = phone;
		newPhoneFriendlyName = phone.friendly_name || '';
		newPhoneAssistantId = phone.assistant_id || '';
		showEditPhoneNumber = true;
	}

	const updateAction = createResource(
		async () => {
			if (!editingPhoneNumber) return;
			const data: PhoneNumberUpdate = {
				friendly_name: newPhoneFriendlyName || undefined,
				assistant_id: newPhoneAssistantId || null
			};
			const updated = await updatePhoneNumber({
				path: { phone_number_id: editingPhoneNumber.id },
				body: data,
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === updated.id ? updated : p));
			showEditPhoneNumber = false;
			editingPhoneNumber = null;
			resetPhoneNumberForm();
			toast.success(m.toasts_phonenumberupdated());
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoupdatephonenumber()), toast: true }
	);

	async function handleUpdatePhoneNumber(e: Event) {
		e.preventDefault();
		await updateAction.run();
	}

	async function handleDeletePhoneNumber(phoneId: string) {
		isDeletingPhoneNumber = phoneId;
		try {
			await deletePhoneNumber({ path: { phone_number_id: phoneId }, throwOnError: true });
			phoneNumbers = phoneNumbers.filter((p) => p.id !== phoneId);
			showDeletePhoneConfirm = null;
			toast.success(m.toasts_phonenumberdeleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodeletephonenumber()));
		} finally {
			isDeletingPhoneNumber = null;
		}
	}

	async function handleTest(phone: PhoneNumber) {
		if (testingPhoneIds.has(phone.id)) return;
		testingPhoneIds = new Set([...testingPhoneIds, phone.id]);
		try {
			const result = await testPhoneNumber({
				path: { phone_number_id: phone.id },
				throwOnError: true
			});
			const fresh = await getPhoneNumber({
				path: { phone_number_id: phone.id },
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === phone.id ? fresh : p));

			if (result.succeeded) {
				toast.success(m.settings_phonebyoc_testsucceeded());
			} else {
				toast.error(m.settings_phonebyoc_testfailed({ reason: result.reason ?? '—' }));
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			const next = new Set(testingPhoneIds);
			next.delete(phone.id);
			testingPhoneIds = next;
		}
	}

	async function handleRetry(phone: PhoneNumber) {
		if (retryingPhoneIds.has(phone.id)) return;
		retryingPhoneIds = new Set([...retryingPhoneIds, phone.id]);
		try {
			const refreshed = await retryByocSip({
				path: { phone_number_id: phone.id },
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === phone.id ? refreshed : p));
			if (refreshed.status === PhoneNumberStatus.ACTIVE) {
				toast.success(m.toasts_sipretried_active());
			} else if (refreshed.status === PhoneNumberStatus.FAILED) {
				toast.error(diagnosticReason(refreshed) ?? m.toasts_sipretried_failed());
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoattachsip()));
		} finally {
			const next = new Set(retryingPhoneIds);
			next.delete(phone.id);
			retryingPhoneIds = next;
		}
	}

	function openRotatePassword(phone: PhoneNumber) {
		showRotatePasswordFor = phone;
		rotatePasswordValue = '';
	}

	const rotateAction = createResource(
		async () => {
			const phone = showRotatePasswordFor;
			if (!phone) return;
			const refreshed = await rotateSipPassword({
				path: { phone_number_id: phone.id },
				body: { sip_password: rotatePasswordValue },
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === phone.id ? refreshed : p));

			if (refreshed.status === PhoneNumberStatus.ACTIVE) {
				toast.success(m.toasts_sippasswordrotated());
				showRotatePasswordFor = null;
				rotatePasswordValue = '';
			} else if (refreshed.status === PhoneNumberStatus.FAILED) {
				toast.error(diagnosticReason(refreshed) ?? m.toasts_sipattachfailed_title());
			}
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoupdate()), toast: true }
	);

	async function handleRotatePassword(e: Event) {
		e.preventDefault();
		await rotateAction.run();
	}

	function getAssistantName(assistantId: string | null): string {
		if (!assistantId) return m.settings_notconfigured();
		const assistant = assistants.find((a) => a.id === assistantId);
		return assistant?.name || m.settings_unknownassistant();
	}

	function lastTestedLabel(phone: PhoneNumber): string {
		if (!phone.last_test_at) return m.settings_phonebyoc_never_tested();
		return m.settings_phonebyoc_lasttested({
			value: formatDate(phone.last_test_at, 'short')
		});
	}
</script>

{#snippet rentalDetails(phone: PhoneNumber)}
	{#if phone.source === PhoneNumberSource.PROVIDER_RENTED || phone.source === PhoneNumberSource.BYOC_FORWARDING}
		<div class="text-muted-foreground mt-2 space-y-1 font-sans text-xs" data-testid="phone-rental-details">
			<p>{m.numbers_rental_fee({ amount: formatCostMinor(phone.monthly_fee_minor, REGION.DEFAULT_CURRENCY, 2) })}</p>
			{#if phone.status === PhoneNumberStatus.SUSPENDED && phone.suspended_until}
				<p class="text-warning-700">{m.numbers_rental_recover_until({ date: formatDate(phone.suspended_until) })}</p>
			{:else if phone.status === PhoneNumberStatus.ACTIVE && phone.next_charged_at}
				<p>{m.numbers_rental_next_charge({ date: formatDate(phone.next_charged_at) })}</p>
			{/if}
		</div>
	{/if}
{/snippet}

{#if phoneNumbers.length > 0}
	<div class="grid gap-4 @xl:grid-cols-3">
		<StatCard title={m.numbers_stat_total()} icon={Hash}>
			{#snippet value()}{phoneNumbers.length}{/snippet}
		</StatCard>
		<StatCard title={m.numbers_stat_active()} icon={CircleCheck}>
			{#snippet value()}{activeCount}{/snippet}
		</StatCard>
		<StatCard title={m.numbers_stat_unassigned()} icon={TriangleAlert}>
			{#snippet value()}{unassignedCount}{/snippet}
			{#snippet subtitle()}
				{#if unassignedCount > 0}
					<p class="text-muted-foreground text-xs">{m.numbers_stat_unassigned_hint()}</p>
				{/if}
			{/snippet}
		</StatCard>
	</div>
{/if}

{#if phonesLoad.isLoading}
	<SkeletonRows />
{:else if phonesLoad.error}
	<LoadError onRetry={() => phonesLoad.run()} />
{:else if phoneNumbers.length === 0}
	<SectionEmpty icon={Phone} title={m.settings_nophonenumbers()} description={m.settings_nophonenumbersdescempty()} />
{:else}
	<div class="grid grid-cols-1 gap-3 md:hidden">
		{#each phoneNumbers as phone (phone.id)}
			{@const reason = diagnosticReason(phone)}
			<Card data-testid="phone-mobile-card">
				<CardContent class="p-4">
					<div class="flex flex-wrap items-start justify-between gap-3">
						<div class="min-w-0 flex-1 basis-48">
							{#if phone.source === PhoneNumberSource.BYOC_FORWARDING && phone.marketed_number}
								<p class="font-mono font-medium">{phone.marketed_number}</p>
								<p class="text-muted-foreground mt-0.5 font-mono text-xs">
									{m.settings_phonefwd_via({ receiver: phone.phone_number })}
								</p>
							{:else}
								<p class="font-mono font-medium">{phone.phone_number}</p>
							{/if}
							{#if phone.friendly_name}
								<p class="text-muted-foreground mt-0.5 text-sm break-words">{phone.friendly_name}</p>
							{/if}
							<div class="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
								<span class="text-muted-foreground inline-flex items-center gap-1">
									{#if phone.source === PhoneNumberSource.BYOC_SIP}
										<Cable class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
									{:else if phone.source === PhoneNumberSource.BYOC_FORWARDING}
										<PhoneForwarded class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
									{:else}
										<Radio class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
									{/if}
									{sourceLabel(phone.source).full}
								</span>
							</div>
							{#if phone.assistant_id}
								<div class="text-muted-foreground mt-1 text-xs">
									{getAssistantName(phone.assistant_id)}
								</div>
							{/if}
						</div>
						<PhoneStatusBadge status={phone.status} />
					</div>
					{@render rentalDetails(phone)}

					{#if phone.status === PhoneNumberStatus.FAILED && reason}
						<div
							class="border-error/30 bg-error/5 mt-3 flex items-start gap-2 rounded-md border p-3 text-xs"
							role="alert"
						>
							<TriangleAlert class="text-error-700 mt-0.5 h-4 w-4 shrink-0" strokeWidth={2} />
							<div class="text-foreground/80 break-words">{reason}</div>
						</div>
					{/if}

					{#if phone.source === PhoneNumberSource.BYOC_SIP}
						<p class="text-muted-foreground mt-3 text-xs">{lastTestedLabel(phone)}</p>
					{/if}

					<div class="mt-3 flex flex-wrap items-center gap-2 border-t pt-3" data-testid="phone-mobile-actions">
						{#if canRetest(phone)}
							<Button
								variant="outline"
								size="sm"
								onclick={() => handleTest(phone)}
								disabled={testingPhoneIds.has(phone.id) ||
									retryingPhoneIds.has(phone.id) ||
									isTransitioning(phone.status)}
							>
								{#if testingPhoneIds.has(phone.id)}
									<Spinner size="sm" class="mr-1.5" />
									{m.settings_phonebyoc_retesting()}
								{:else}
									<RefreshCw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
									{m.settings_phonebyoc_retest()}
								{/if}
							</Button>
						{/if}
						{#if phone.source === PhoneNumberSource.BYOC_SIP && phone.status === PhoneNumberStatus.FAILED}
							<Button
								variant="default"
								size="sm"
								onclick={() => handleRetry(phone)}
								disabled={retryingPhoneIds.has(phone.id) ||
									testingPhoneIds.has(phone.id) ||
									isTransitioning(phone.status)}
							>
								{#if retryingPhoneIds.has(phone.id)}
									<Spinner size="sm" class="mr-1.5" />
									{m.settings_phonebyoc_retrying()}
								{:else}
									<RotateCcw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
									{m.settings_phonebyoc_retry()}
								{/if}
							</Button>
						{/if}
						{#if phone.source === PhoneNumberSource.BYOC_SIP}
							<Button
								variant="outline"
								size="sm"
								onclick={() => openRotatePassword(phone)}
								disabled={isTransitioning(phone.status)}
								title={m.settings_phonebyoc_rotate_password()}
								aria-label={m.settings_phonebyoc_rotate_password()}
							>
								<KeyRound class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
								{m.settings_phonebyoc_rotate_password_short()}
							</Button>
						{/if}
						{#if phone.source === PhoneNumberSource.BYOC_FORWARDING}
							<Button variant="outline" size="sm" onclick={() => (forwardingInstructionsFor = phone)}>
								<PhoneForwarded class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
								{m.settings_phonefwd_showcode()}
							</Button>
						{/if}
						<RowActions
							class="ml-auto"
							actions={[
								{ label: m.common_edit(), icon: Pencil, onclick: () => openEditPhoneNumber(phone) },
								{
									label: m.common_delete(),
									icon: Trash2,
									kind: 'destructive',
									busy: isDeletingPhoneNumber === phone.id,
									disabled: isTransitioning(phone.status),
									onclick: () => (showDeletePhoneConfirm = phone.id)
								}
							]}
						/>
					</div>
				</CardContent>
			</Card>
		{/each}
	</div>

	<Card class="hidden md:block">
		<div class="overflow-x-auto">
			<Table>
				<TableHeader>
					<TableRow>
						<SortableTableHead
							column="number"
							label={m.settings_phonenumber()}
							sortColumn={phoneSortColumn}
							sortDirection={phoneSortDirection}
							ontoggle={handlePhoneSort}
						/>
						<SortableTableHead
							column="source"
							label={m.settings_phonenumber_source()}
							sortColumn={phoneSortColumn}
							sortDirection={phoneSortDirection}
							ontoggle={handlePhoneSort}
						/>
						<SortableTableHead
							column="assistant"
							label={m.settings_inboundassistant()}
							sortColumn={phoneSortColumn}
							sortDirection={phoneSortDirection}
							ontoggle={handlePhoneSort}
						/>
						<SortableTableHead
							column="status"
							label={m.common_status()}
							sortColumn={phoneSortColumn}
							sortDirection={phoneSortDirection}
							ontoggle={handlePhoneSort}
						/>
						<TableHead class="text-right">{m.common_actions()}</TableHead>
					</TableRow>
				</TableHeader>
				<TableBody>
					{#each sortedPhoneNumbers as phone (phone.id)}
						{@const reason = diagnosticReason(phone)}
						<TableRow>
							<TableCell class="font-mono">
								{#if phone.source === PhoneNumberSource.BYOC_FORWARDING && phone.marketed_number}
									<div>{phone.marketed_number}</div>
									<div class="text-muted-foreground mt-0.5 font-mono text-xs">
										{m.settings_phonefwd_via({ receiver: phone.phone_number })}
									</div>
								{:else}
									<div>{phone.phone_number}</div>
								{/if}
								{#if phone.friendly_name}
									<div class="text-muted-foreground mt-0.5 font-sans text-xs">{phone.friendly_name}</div>
								{/if}
								{@render rentalDetails(phone)}
							</TableCell>
							<TableCell>
								<span
									class="text-muted-foreground inline-flex items-center gap-1.5 text-xs"
									title={phone.source === PhoneNumberSource.BYOC_SIP ? lastTestedLabel(phone) : undefined}
								>
									{#if phone.source === PhoneNumberSource.BYOC_SIP}
										<Cable class="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
									{:else if phone.source === PhoneNumberSource.BYOC_FORWARDING}
										<PhoneForwarded class="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
									{:else}
										<Radio class="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
									{/if}
									{sourceLabel(phone.source).full}
								</span>
							</TableCell>
							<TableCell>{getAssistantName(phone.assistant_id)}</TableCell>
							<TableCell>
								<div class="space-y-1.5">
									<PhoneStatusBadge status={phone.status} />
									{#if phone.status === PhoneNumberStatus.FAILED && reason}
										<div
											class="border-error/30 bg-error/5 flex max-w-xs items-start gap-1.5 rounded-md border p-2 text-xs"
											role="alert"
										>
											<TriangleAlert class="text-error-700 mt-0.5 h-3.5 w-3.5 shrink-0" strokeWidth={2} />
											<span class="text-foreground/80 break-words">{reason}</span>
										</div>
									{/if}
								</div>
							</TableCell>
							<TableCell class="text-right">
								<div class="flex justify-end gap-2">
									{#if canRetest(phone)}
										<Button
											variant="outline"
											size="sm"
											onclick={() => handleTest(phone)}
											disabled={testingPhoneIds.has(phone.id) ||
												retryingPhoneIds.has(phone.id) ||
												isTransitioning(phone.status)}
										>
											{#if testingPhoneIds.has(phone.id)}
												<Spinner size="sm" class="mr-1.5" />
												{m.settings_phonebyoc_retesting()}
											{:else}
												<RefreshCw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
												{m.settings_phonebyoc_retest()}
											{/if}
										</Button>
									{/if}
									{#if phone.source === PhoneNumberSource.BYOC_SIP && phone.status === PhoneNumberStatus.FAILED}
										<Button
											variant="default"
											size="sm"
											onclick={() => handleRetry(phone)}
											disabled={retryingPhoneIds.has(phone.id) ||
												testingPhoneIds.has(phone.id) ||
												isTransitioning(phone.status)}
										>
											{#if retryingPhoneIds.has(phone.id)}
												<Spinner size="sm" class="mr-1.5" />
												{m.settings_phonebyoc_retrying()}
											{:else}
												<RotateCcw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
												{m.settings_phonebyoc_retry()}
											{/if}
										</Button>
									{/if}
									{#if phone.source === PhoneNumberSource.BYOC_SIP}
										<Button
											variant="outline"
											size="sm"
											onclick={() => openRotatePassword(phone)}
											disabled={isTransitioning(phone.status)}
											title={m.settings_phonebyoc_rotate_password()}
											aria-label={m.settings_phonebyoc_rotate_password()}
										>
											<KeyRound class="h-3.5 w-3.5" strokeWidth={2} />
										</Button>
									{/if}
									{#if phone.source === PhoneNumberSource.BYOC_FORWARDING}
										<Button variant="outline" size="sm" onclick={() => (forwardingInstructionsFor = phone)}>
											<PhoneForwarded class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
											{m.settings_phonefwd_showcode()}
										</Button>
									{/if}
									<RowActions
										actions={[
											{ label: m.common_edit(), icon: Pencil, onclick: () => openEditPhoneNumber(phone) },
											{
												label: m.common_delete(),
												icon: Trash2,
												kind: 'destructive',
												busy: isDeletingPhoneNumber === phone.id,
												disabled: isTransitioning(phone.status),
												onclick: () => (showDeletePhoneConfirm = phone.id)
											}
										]}
									/>
								</div>
							</TableCell>
						</TableRow>
					{/each}
				</TableBody>
			</Table>
		</div>
	</Card>
{/if}

{#if signature && signatureNumber}
	<CallSignatureCard
		{signature}
		displayNumber={signatureNumber}
		showByocNote={hasByocNumber}
		onConnectOwnNumber={connectOwnNumber}
	/>
{/if}

<AddNumberWizard
	open={showAddWizard}
	initialStep={wizardStep}
	{assistants}
	onAttached={handleWizardAttached}
	onClose={() => {
		showAddWizard = false;
		wizardStep = 'goal';
	}}
/>

<ForwardingInstructionsDialog phone={forwardingInstructionsFor} onClose={() => (forwardingInstructionsFor = null)} />

<Dialog
	bind:open={showEditPhoneNumber}
	title={m.settings_editphonenumber()}
	onOpenChange={(open) => {
		if (!open) {
			editingPhoneNumber = null;
			resetPhoneNumberForm();
		}
	}}
>
	{#if editingPhoneNumber}
		<form onsubmit={handleUpdatePhoneNumber} class="space-y-6">
			<div class="space-y-1">
				<Label class="text-muted-foreground text-xs tracking-wide uppercase">{m.settings_phonenumber()}</Label>
				<div class="bg-muted border-border flex items-center justify-between gap-3 rounded-lg border p-3">
					<span class="min-w-0 truncate font-mono text-base font-medium">{editingPhoneNumber.phone_number}</span>
					<CopyButton text={editingPhoneNumber.phone_number} title={m.settings_phone_copy_number()} class="shrink-0" />
				</div>
			</div>

			<div class="space-y-4">
				<div class="space-y-2">
					<Label for="editFriendlyName">{m.settings_friendlyname()}</Label>
					<Input
						id="editFriendlyName"
						bind:value={newPhoneFriendlyName}
						placeholder={m.settings_friendlynameplaceholder()}
						disabled={updateAction.isLoading}
					/>
				</div>
				<div class="space-y-2">
					<Label for="editAssistantId">{m.settings_inboundassistant()}</Label>
					<Select
						id="editAssistantId"
						bind:value={newPhoneAssistantId}
						disabled={updateAction.isLoading}
						placeholder={m.settings_noassistant()}
						options={[
							{ value: '', label: m.settings_noassistant() },
							...assistants.map((a) => ({ value: a.id, label: a.name }))
						]}
					/>
					<p class="text-muted-foreground text-xs">{m.settings_inboundassistanthint()}</p>
				</div>
			</div>

			<div class="flex justify-end gap-2 border-t pt-4">
				<Button
					variant="outline"
					type="button"
					onclick={() => {
						showEditPhoneNumber = false;
						editingPhoneNumber = null;
						resetPhoneNumberForm();
					}}
					disabled={updateAction.isLoading}
				>
					{m.common_cancel()}
				</Button>
				<Button type="submit" disabled={updateAction.isLoading}>
					{#if updateAction.isLoading}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.common_save()}
				</Button>
			</div>
		</form>
	{/if}
</Dialog>

<Dialog
	open={showRotatePasswordFor !== null}
	title={m.settings_phonebyoc_rotate_password()}
	onOpenChange={(open) => {
		if (!open && !rotateAction.isLoading) {
			showRotatePasswordFor = null;
			rotatePasswordValue = '';
		}
	}}
>
	{#if showRotatePasswordFor}
		<form onsubmit={handleRotatePassword} class="space-y-4">
			<div class="space-y-1">
				<Label class="text-muted-foreground text-xs tracking-wide uppercase">
					{m.settings_phonenumber()}
				</Label>
				<p class="font-mono text-sm">{showRotatePasswordFor.phone_number}</p>
			</div>

			<div class="space-y-2">
				<Label for="rotateSipPassword">{m.settings_phonebyoc_rotate_password_newvalue()}</Label>
				<Input
					id="rotateSipPassword"
					type="password"
					autocomplete="new-password"
					bind:value={rotatePasswordValue}
					placeholder={m.settings_phonebyoc_passwordplaceholder()}
					disabled={rotateAction.isLoading}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_phonebyoc_rotate_password_hint()}</p>
			</div>

			<div class="flex justify-end gap-2 border-t pt-4">
				<Button
					variant="outline"
					type="button"
					onclick={() => {
						showRotatePasswordFor = null;
						rotatePasswordValue = '';
					}}
					disabled={rotateAction.isLoading}
				>
					{m.common_cancel()}
				</Button>
				<Button type="submit" disabled={rotateAction.isLoading}>
					{#if rotateAction.isLoading}
						<Spinner size="sm" class="mr-2" />
						{m.settings_phonebyoc_rotating_password()}
					{:else}
						{m.common_save()}
					{/if}
				</Button>
			</div>
		</form>
	{/if}
</Dialog>

<Dialog
	open={showDeletePhoneConfirm !== null}
	title={m.settings_deletephonenumber()}
	onOpenChange={(open) => {
		if (!open) showDeletePhoneConfirm = null;
	}}
>
	<p class="text-muted-foreground mb-6">{m.settings_deletephonenumberconfirm()}</p>
	<div class="flex justify-end gap-2">
		<Button variant="outline" onclick={() => (showDeletePhoneConfirm = null)}>
			{m.common_cancel()}
		</Button>
		<Button
			variant="destructive"
			onclick={() => showDeletePhoneConfirm && handleDeletePhoneNumber(showDeletePhoneConfirm)}
			disabled={isDeletingPhoneNumber !== null}
		>
			{#if isDeletingPhoneNumber}
				<Spinner size="sm" class="mr-2" />
			{/if}
			{m.common_confirm()}
		</Button>
	</div>
</Dialog>
