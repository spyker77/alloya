<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import { tick } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { isValidE164 } from '$lib/utils';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { DateTimePicker } from '$lib/components/ui/date-time-picker';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Alert } from '$lib/components/ui/alert';
	import type { AssistantResponse as Assistant } from '$lib/api/generated';
	import { validateCron, ScheduleType, type ScheduleTypeType } from '$lib/constants';
	import { Upload, FileText, Trash2 } from 'lucide-svelte';

	let {
		name = $bindable(''),
		description = $bindable(''),
		assistantId = $bindable(''),
		scheduleType = $bindable<ScheduleTypeType>(ScheduleType.IMMEDIATE),
		scheduledAt = $bindable(''),
		cronExpression = $bindable(''),
		callList = $bindable<Array<{ phone: string; name?: string | null }>>([]),
		assistants = [],
		disabled = false
	}: {
		name: string;
		description: string;
		assistantId: string;
		scheduleType: ScheduleTypeType;
		scheduledAt: string;
		cronExpression: string;
		callList: Array<{ phone: string; name?: string | null }>;
		assistants: Assistant[];
		disabled: boolean;
	} = $props();

	// Internal state
	let isDragOver = $state(false);
	let csvError = $state('');
	let uploadedFileName = $state('');
	let cronError = $state('');

	// Validation error state
	let nameError = $state('');
	let assistantError = $state('');
	let callListError = $state('');

	export async function validate(): Promise<boolean> {
		nameError = name.trim() ? '' : m.campaigns_form_namerequired();
		assistantError = assistantId ? '' : m.campaigns_form_assistantrequired();
		callListError = callList.length > 0 ? '' : m.campaigns_form_nocontacts();

		const hasError = !!(nameError || assistantError || callListError || cronError);
		if (hasError) {
			await tick();
			const el = document.querySelector('[aria-invalid="true"]') as HTMLElement;
			el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
			el?.focus();
		}
		return !hasError;
	}

	$effect(() => {
		if (scheduleType === ScheduleType.RECURRING && cronExpression) {
			cronError = validateCron(cronExpression) ? '' : m.campaigns_form_croninvalid();
		} else {
			cronError = '';
		}
	});

	function validateAndParseCSV(text: string): {
		valid: boolean;
		data?: Array<{ phone: string; name?: string | null }>;
		error?: string;
	} {
		const lines = text
			.trim()
			.split('\n')
			.filter((line) => line.trim());

		if (lines.length === 0) {
			return { valid: false, error: m.campaigns_form_csvempty() };
		}

		const contacts: Array<{ phone: string; name?: string | null }> = [];

		for (let i = 0; i < lines.length; i++) {
			const line = lines[i].trim();
			if (!line) continue;

			const parts = line.split(',').map((p) => p.trim());
			const phone = parts[0];
			const contactName = parts[1] || undefined;

			if (!isValidE164(phone)) {
				return {
					valid: false,
					error: m.campaigns_form_csvinvalidphone({ line: i + 1, phone })
				};
			}

			contacts.push({ phone, name: contactName });
		}

		if (contacts.length === 0) {
			return { valid: false, error: m.campaigns_form_csvnocontacts() };
		}

		return { valid: true, data: contacts };
	}

	function handleDragOver(e: DragEvent) {
		e.preventDefault();
		e.stopPropagation();
		isDragOver = true;
	}

	function handleDragLeave(e: DragEvent) {
		e.preventDefault();
		e.stopPropagation();
		isDragOver = false;
	}

	function handleDrop(e: DragEvent) {
		e.preventDefault();
		e.stopPropagation();
		isDragOver = false;

		const files = e.dataTransfer?.files;
		if (files && files.length > 0) {
			handleFile(files[0]);
		}
	}

	function handleFileInput(e: Event) {
		const target = e.target as HTMLInputElement;
		const file = target.files?.[0];
		if (file) {
			handleFile(file);
		}
		target.value = ''; // Reset input
	}

	function handleFile(file: File) {
		csvError = '';
		callListError = '';

		if (!file.name.endsWith('.csv')) {
			csvError = m.campaigns_form_csvinvalidformat();
			return;
		}

		const reader = new FileReader();
		reader.onload = (event) => {
			const text = event.target?.result as string;
			if (text) {
				const result = validateAndParseCSV(text);
				if (result.valid && result.data) {
					callList = result.data;
					uploadedFileName = file.name;
					csvError = '';
					toast.success(m.campaigns_form_csvuploadsuccess({ count: result.data.length }));
				} else {
					csvError = result.error || m.campaigns_form_csvinvalid();
					callList = [];
					uploadedFileName = '';
				}
			}
		};
		reader.onerror = () => {
			csvError = m.campaigns_form_csvreaderror();
		};
		reader.readAsText(file);
	}

	function removeContacts() {
		callList = [];
		uploadedFileName = '';
		csvError = '';
	}
</script>

<!-- Basic Information -->
<Card>
	<CardHeader>
		<CardTitle>{m.campaigns_form_createtitle()}</CardTitle>
		<CardDescription>{m.campaigns_form_createdescription()}</CardDescription>
	</CardHeader>
	<CardContent class="space-y-4">
		<div class="grid gap-4 md:grid-cols-2">
			<div class="space-y-2">
				<Label for="name">{m.campaigns_form_name()} *</Label>
				<Input
					id="name"
					placeholder={m.campaigns_form_nameplaceholder()}
					bind:value={name}
					enterkeyhint="next"
					required
					{disabled}
					class={nameError ? 'border-destructive' : ''}
					aria-invalid={nameError ? 'true' : undefined}
					aria-describedby={nameError ? 'campaign-name-error' : undefined}
					oninput={() => (nameError = '')}
				/>
				{#if nameError}
					<p id="campaign-name-error" class="text-destructive text-xs">{nameError}</p>
				{/if}
			</div>
			<div class="space-y-2">
				<Label for="assistant">{m.campaigns_form_assistant()} *</Label>
				<Select
					id="assistant"
					bind:value={assistantId}
					placeholder={m.calls_form_selectassistant()}
					options={assistants.map((a) => ({ value: a.id, label: a.name }))}
					{disabled}
					required
					class={assistantError ? 'border-destructive' : ''}
					onchange={() => (assistantError = '')}
				/>
				{#if assistantError}
					<p id="campaign-assistant-error" class="text-destructive text-xs">{assistantError}</p>
				{/if}
			</div>
		</div>

		<div class="space-y-2">
			<Label for="description">{m.campaigns_form_description()}</Label>
			<Input
				id="description"
				placeholder={m.campaigns_form_descriptionplaceholder()}
				bind:value={description}
				{disabled}
			/>
		</div>
	</CardContent>
</Card>

<!-- Schedule -->
<Card>
	<CardHeader>
		<CardTitle>{m.campaigns_form_scheduletype()}</CardTitle>
		<CardDescription>{m.campaigns_form_schedulehelp()}</CardDescription>
	</CardHeader>
	<CardContent class="space-y-4">
		<div class="grid gap-4 md:grid-cols-2">
			<div class="space-y-2">
				<Label for="scheduleType">{m.campaigns_form_scheduletype()}</Label>
				<Select
					id="scheduleType"
					bind:value={scheduleType}
					options={[
						{ value: ScheduleType.IMMEDIATE, label: m.campaigns_form_immediate() },
						{ value: ScheduleType.SCHEDULED, label: m.campaigns_form_scheduled() },
						{ value: ScheduleType.RECURRING, label: m.campaigns_form_recurring() }
					]}
					{disabled}
				/>
			</div>

			{#if scheduleType === ScheduleType.SCHEDULED}
				<div class="space-y-2">
					<Label for="scheduledAt">{m.campaigns_form_scheduledat()}</Label>
					<DateTimePicker
						id="scheduledAt"
						bind:value={scheduledAt}
						placeholder={m.campaigns_form_selectdatetime()}
						{disabled}
					/>
				</div>
			{/if}

			{#if scheduleType === ScheduleType.RECURRING}
				<div class="space-y-2">
					<Label for="cronExpression">{m.campaigns_form_cronexpression()}</Label>
					<Input
						id="cronExpression"
						placeholder="0 9 * * 1-5"
						bind:value={cronExpression}
						{disabled}
						class={cronError ? 'border-destructive' : ''}
						aria-invalid={cronError ? 'true' : undefined}
						aria-describedby={cronError ? 'cronExpression-error' : undefined}
					/>
					{#if cronError}
						<p id="cronExpression-error" class="text-destructive text-xs">{cronError}</p>
					{:else}
						<p class="text-muted-foreground text-xs">{m.campaigns_form_cronhelp()}</p>
					{/if}
				</div>
			{/if}
		</div>
	</CardContent>
</Card>

<!-- Contacts - Drag and Drop -->
<Card>
	<CardHeader>
		<CardTitle>{m.campaigns_form_calllist()}</CardTitle>
		<CardDescription>{m.campaigns_form_csvformathelp()}</CardDescription>
	</CardHeader>
	<CardContent class="space-y-4">
		{#if callList.length === 0}
			<!-- Upload Zone -->
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div
				ondragover={handleDragOver}
				ondragleave={handleDragLeave}
				ondrop={handleDrop}
				class="relative flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed p-12 text-center transition-colors {isDragOver
					? 'border-primary bg-primary/5'
					: csvError || callListError
						? 'border-destructive bg-destructive/5'
						: 'border-muted-foreground/25 hover:border-muted-foreground/50'} {disabled
					? 'cursor-not-allowed opacity-50'
					: ''}"
				aria-invalid={callListError ? 'true' : undefined}
			>
				<input
					type="file"
					accept=".csv,text/csv"
					onchange={handleFileInput}
					class="absolute inset-0 cursor-pointer opacity-0"
					{disabled}
					aria-label={m.campaigns_form_uploadcsv()}
				/>
				<div class="flex flex-col items-center gap-4">
					<div
						class="flex h-16 w-16 items-center justify-center rounded-2xl {isDragOver
							? 'bg-primary/20 text-primary'
							: csvError || callListError
								? 'bg-destructive/20 text-destructive'
								: 'bg-muted text-muted-foreground'}"
					>
						<Upload class="h-8 w-8" />
					</div>
					<div class="space-y-2">
						<p class="font-medium">{m.campaigns_form_dropcsvhere()}</p>
						<p class="text-muted-foreground text-sm">{m.campaigns_form_orclicktobrowse()}</p>
						<p class="text-muted-foreground text-xs">{m.campaigns_form_csvformatexample()}</p>
					</div>
				</div>
			</div>

			{#if csvError || callListError}
				<Alert variant="error">{csvError || callListError}</Alert>
			{/if}
		{:else}
			<!-- Contacts Preview -->
			<div class="space-y-4">
				<div class="flex items-center justify-between">
					<div class="flex items-center gap-2">
						<FileText class="text-success h-5 w-5" />
						<div>
							<p class="text-sm font-medium">
								{uploadedFileName || m.campaigns_form_existingcontacts()}
							</p>
							<p class="text-muted-foreground text-xs">
								{m.campaigns_form_contactsloaded({ count: callList.length })}
							</p>
						</div>
					</div>
					{#if !disabled}
						<Button
							type="button"
							variant="ghost"
							size="sm"
							onclick={removeContacts}
							class="text-destructive hover:text-destructive hover:bg-destructive/10 h-9 w-9 shrink-0 p-0"
							aria-label={m.campaigns_removecontacts()}
						>
							<Trash2 class="h-4 w-4" />
						</Button>
					{/if}
				</div>

				<!-- Preview Table -->
				<div class="bg-muted/50 max-h-64 overflow-y-auto rounded-xl">
					<table class="w-full text-sm">
						<thead class="bg-muted sticky top-0">
							<tr>
								<th class="border-border border-b px-4 py-2 text-left font-medium">#</th>
								<th class="border-border border-b px-4 py-2 text-left font-medium">
									{m.campaigns_form_phone()}
								</th>
								<th class="border-border border-b px-4 py-2 text-left font-medium">
									{m.campaigns_form_contactname()}
								</th>
							</tr>
						</thead>
						<tbody>
							{#each callList.slice(0, 50) as contact, i (i)}
								<tr class="border-border border-b last:border-0">
									<td class="text-muted-foreground px-4 py-2">{i + 1}</td>
									<td class="px-4 py-2 font-mono">{contact.phone}</td>
									<td class="text-muted-foreground px-4 py-2">{contact.name || '-'}</td>
								</tr>
							{/each}
							{#if callList.length > 50}
								<tr>
									<td colspan="3" class="text-muted-foreground px-4 py-2 text-center text-xs">
										{m.campaigns_form_showingfirst50()} ({callList.length}
										{m.campaigns_form_total()})
									</td>
								</tr>
							{/if}
						</tbody>
					</table>
				</div>
			</div>
		{/if}
	</CardContent>
</Card>
