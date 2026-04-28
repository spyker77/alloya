<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { toast } from 'svelte-sonner';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Camera, Trash2 } from 'lucide-svelte';
	import { getErrorMessage } from '$lib/utils';
	import { deleteAvatar, uploadAvatar } from '$lib/api/generated';
	import type { AssistantResponse as Assistant } from '$lib/api/generated';
	import Avatar from './avatar.svelte';

	interface Props {
		assistant: Assistant;
		/** Fired after a successful upload or delete so the parent page can
		 *  refresh its local copy without an extra GET. */
		onchange: (updated: Assistant) => void;
	}

	let { assistant, onchange }: Props = $props();

	// Mirror of backend SUPPORTED_AVATAR_MIMES / MAX_AVATAR_SIZE. Kept in
	// sync manually — if the backend tightens these, update both sides.
	// Errors surface through toasts, not visible hint text (hover pattern).
	const ACCEPT = 'image/png,image/jpeg,image/webp';
	const MAX_BYTES = 2 * 1024 * 1024;

	let isUploading = $state(false);
	let isDeleting = $state(false);
	let fileInput = $state<HTMLInputElement | null>(null);

	async function handleFile(file: File) {
		if (file.size > MAX_BYTES) {
			toast.error(m.assistants_avatar_toolarge());
			return;
		}
		if (!ACCEPT.split(',').includes(file.type)) {
			toast.error(m.assistants_avatar_unsupportedtype());
			return;
		}

		isUploading = true;
		try {
			const updated = await uploadAvatar({
				path: { assistant_id: assistant.id },
				body: { file },
				throwOnError: true
			});
			onchange(updated);
			toast.success(m.assistants_avatar_uploaded());
		} catch (err) {
			toast.error(getErrorMessage(err, m.assistants_avatar_uploadfailed()));
		} finally {
			isUploading = false;
			// Clear the input so the same file can be re-selected.
			if (fileInput) fileInput.value = '';
		}
	}

	function handleInputChange(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		if (file) handleFile(file);
	}

	async function handleDelete() {
		if (!hasCustomAvatar || isDeleting) return;
		isDeleting = true;
		try {
			const updated = await deleteAvatar({ path: { assistant_id: assistant.id }, throwOnError: true });
			onchange(updated);
			toast.success(m.assistants_avatar_removed());
		} catch (err) {
			toast.error(getErrorMessage(err, m.assistants_avatar_removefailed()));
		} finally {
			isDeleting = false;
		}
	}

	const hasCustomAvatar = $derived(Boolean(assistant.avatar_url));
	const busy = $derived(isUploading || isDeleting);

	function pickFile() {
		if (busy) return;
		fileInput?.click();
	}
</script>

<!--
	Avatar with hover-revealed actions. At rest the raw ``Avatar`` is shown
	plain — visually identical to the read-only preview on the hire-new page.
	On pointer hover or keyboard focus a dark overlay appears with the action
	icons centered inside: Camera (upload / replace) and, when a custom photo
	exists, Trash2 (remove). Both icons occupy the same visual zone and share
	the same visibility rule. No always-visible corner chrome.
-->
<div class="group relative inline-flex shrink-0">
	<Avatar id={assistant.id} name={assistant.name} avatarUrl={assistant.avatar_url} size="md" />

	<!--
		Hover overlay. ``pointer-events-none`` by default so it doesn't block
		clicks when invisible; flipped to ``auto`` on hover/focus so the
		buttons inside become clickable.
	-->
	<div
		class="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 rounded-full bg-black/60 opacity-0 transition-opacity group-focus-within:pointer-events-auto group-focus-within:opacity-100 group-hover:pointer-events-auto group-hover:opacity-100"
	>
		<button
			type="button"
			onclick={pickFile}
			disabled={busy}
			aria-label={hasCustomAvatar ? m.assistants_avatar_replace() : m.assistants_avatar_upload()}
			title={hasCustomAvatar ? m.assistants_avatar_replace() : m.assistants_avatar_upload()}
			class="focus-visible:ring-ring flex h-6 w-6 items-center justify-center rounded-full text-white transition-colors hover:text-white/80 focus:outline-none focus-visible:ring-2 disabled:cursor-wait"
		>
			{#if isUploading}
				<Spinner class="h-4 w-4" />
			{:else}
				<Camera class="h-4 w-4" aria-hidden="true" />
			{/if}
		</button>
		{#if hasCustomAvatar}
			<button
				type="button"
				onclick={handleDelete}
				disabled={busy}
				aria-label={m.assistants_avatar_remove()}
				title={m.assistants_avatar_remove()}
				class="focus-visible:ring-ring hover:text-destructive flex h-6 w-6 items-center justify-center rounded-full text-white transition-colors focus:outline-none focus-visible:ring-2 disabled:cursor-wait"
			>
				{#if isDeleting}
					<Spinner class="h-4 w-4" />
				{:else}
					<Trash2 class="h-4 w-4" aria-hidden="true" />
				{/if}
			</button>
		{/if}
	</div>

	<input
		bind:this={fileInput}
		type="file"
		accept={ACCEPT}
		class="hidden"
		onchange={handleInputChange}
		aria-label={m.assistants_avatar_upload()}
	/>
</div>
