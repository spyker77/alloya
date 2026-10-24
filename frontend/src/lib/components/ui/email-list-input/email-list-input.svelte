<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { Button } from '#lib/components/ui/button/index.js';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Plus, X } from '@lucide/svelte';

	interface Props {
		id?: string;
		emails: string[];
		draft?: string;
		onchange: (emails: string[]) => void;
		maxEmails?: number;
		placeholder?: string;
		helpText?: string;
		disabled?: boolean;
		'aria-label'?: string;
	}

	let {
		id,
		emails,
		draft = $bindable(''),
		onchange,
		maxEmails,
		placeholder,
		helpText,
		disabled = false,
		'aria-label': ariaLabel = m.auth_email()
	}: Props = $props();

	let emailError = $state('');

	function isValidEmail(email: string): boolean {
		const emailRegex = /^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$/;
		return emailRegex.test(email);
	}

	export function validate(): boolean {
		if (disabled) return true;
		emailError = '';
		const trimmed = draft.trim();
		if (!trimmed) return true;

		if (!isValidEmail(trimmed)) {
			emailError = m.assistants_form_transcriptemailinvalid();
			return false;
		}

		const [local, domain] = trimmed.split('@');
		const email = `${local}@${domain.toLowerCase()}`;
		if (emails.includes(email)) {
			emailError = m.assistants_form_transcriptemailduplicate();
			return false;
		}
		if (maxEmails !== undefined && emails.length >= maxEmails) {
			emailError = m.assistants_form_transcriptemaillimit({ count: maxEmails });
			return false;
		}

		onchange([...emails, email]);
		draft = '';
		return true;
	}

	function removeEmail(index: number) {
		emailError = '';
		onchange(emails.filter((_, idx) => idx !== index));
	}
</script>

<div class="space-y-2">
	<Field error={emailError} hint={helpText}>
		{#snippet control(props)}
			<div class="flex gap-2">
				<EmailInput
					{...props}
					id={id ?? props.id}
					autocomplete="off"
					{placeholder}
					bind:value={draft}
					{disabled}
					aria-label={ariaLabel}
					class="min-w-0 flex-1"
					oninput={() => (emailError = '')}
					onkeydown={(e) => {
						if (e.key === 'Enter' && !e.isComposing) {
							e.preventDefault();
							validate();
						}
					}}
				/>
				<Button type="button" variant="outline" disabled={disabled || !draft.trim()} onclick={validate}>
					<Plus class="h-4 w-4" />
					{m.common_add()}
				</Button>
			</div>
		{/snippet}
	</Field>
	{#if emails.length > 0}
		<ul class="flex flex-wrap gap-2">
			{#each emails as email, i (email)}
				<li class="bg-muted flex max-w-full min-w-0 items-center gap-1 rounded-full py-1 pr-1 pl-4 text-sm">
					<span class="min-w-0 flex-1 wrap-anywhere">{email}</span>
					<Button
						type="button"
						variant="ghost"
						size="icon"
						class="text-muted-foreground hover:text-destructive h-8 w-8 shrink-0 pointer-coarse:h-11 pointer-coarse:w-11"
						onclick={() => removeEmail(i)}
						{disabled}
						aria-label={`${m.common_remove()}: ${email}`}
					>
						<X class="h-4 w-4" />
					</Button>
				</li>
			{/each}
		</ul>
	{/if}
</div>
