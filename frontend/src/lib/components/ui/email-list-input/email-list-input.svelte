<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Button } from '$lib/components/ui/button';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Plus, X } from '@lucide/svelte';

	interface Props {
		emails: string[];
		onchange: (emails: string[]) => void;
		placeholder?: string;
		helpText?: string;
		disabled?: boolean;
		'aria-label'?: string;
	}

	let {
		emails,
		onchange,
		placeholder,
		helpText,
		disabled = false,
		'aria-label': ariaLabel = m.auth_email()
	}: Props = $props();

	let newEmail = $state('');
	let emailError = $state('');

	function isValidEmail(email: string): boolean {
		const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
		return emailRegex.test(email);
	}

	function addEmail() {
		emailError = '';
		const trimmed = newEmail.trim();
		if (!trimmed) return;

		if (!isValidEmail(trimmed)) {
			emailError = m.assistants_form_transcriptemailinvalid();
			return;
		}

		if (emails.includes(trimmed)) {
			emailError = m.assistants_form_transcriptemailduplicate();
			return;
		}

		onchange([...emails, trimmed]);
		newEmail = '';
	}

	function removeEmail(index: number) {
		onchange(emails.filter((_, idx) => idx !== index));
	}
</script>

<div class="space-y-2">
	<div class="flex gap-2">
		<EmailInput
			autocomplete="off"
			{placeholder}
			bind:value={newEmail}
			{disabled}
			aria-label={ariaLabel}
			class="flex-1 {emailError ? 'border-destructive focus:ring-destructive' : ''}"
			oninput={() => (emailError = '')}
			onkeydown={(e) => {
				if (e.key === 'Enter') {
					e.preventDefault();
					addEmail();
				}
			}}
			aria-describedby={emailError ? 'email-input-error' : undefined}
		/>
		<Button type="button" variant="outline" disabled={disabled || !newEmail} onclick={addEmail}>
			<Plus class="mr-2 h-4 w-4" />
			{m.common_add()}
		</Button>
	</div>
	{#if emailError}
		<p id="email-input-error" class="text-error-700 text-xs">{emailError}</p>
	{:else if helpText}
		<p class="text-muted-foreground text-xs">{helpText}</p>
	{/if}
	{#if emails.length > 0}
		<div class="space-y-2">
			{#each emails as email, i (email)}
				<div class="bg-muted flex items-center justify-between gap-2 rounded-lg px-3 py-2 text-sm">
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
				</div>
			{/each}
		</div>
	{/if}
</div>
