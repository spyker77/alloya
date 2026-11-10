<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { toast } from 'svelte-sonner';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Camera, Trash2 } from '@lucide/svelte';
	import Avatar from './avatar.svelte';
	import { AVATAR_ACCEPT, validateAvatarFile } from './helpers';

	type Size = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

	interface Props {
		name: string;
		id?: string;
		seed?: string;
		previewUrl?: string | null;
		size?: Size;
		busy?: boolean;
		canRemove?: boolean;
		disabled?: boolean;
		onpick: (file: File) => void;
		onremove?: () => void;
	}

	let {
		name,
		id,
		seed,
		previewUrl = null,
		size = 'lg',
		busy = false,
		canRemove = false,
		disabled = false,
		onpick,
		onremove
	}: Props = $props();

	let fileInput = $state<HTMLInputElement | null>(null);

	function pickFile() {
		if (busy || disabled) return;
		fileInput?.click();
	}

	function handleInputChange(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (!file) return;
		const err = validateAvatarFile(file);
		if (err === 'toolarge') return toast.error(m.assistants_avatar_toolarge());
		if (err === 'unsupported') return toast.error(m.assistants_avatar_unsupportedtype());
		onpick(file);
	}
</script>

<div
	class="group relative inline-flex shrink-0 pointer-coarse:flex-col pointer-coarse:items-center pointer-coarse:gap-1"
>
	<Avatar {name} {id} {seed} avatarUrl={previewUrl} {size} />

	<div
		class="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 rounded-full bg-black/60 opacity-0 transition-opacity group-focus-within:pointer-events-auto group-focus-within:opacity-100 group-hover:pointer-events-auto group-hover:opacity-100 pointer-coarse:pointer-events-auto pointer-coarse:static pointer-coarse:bg-transparent pointer-coarse:opacity-100"
	>
		<button
			type="button"
			onclick={pickFile}
			disabled={busy || disabled}
			aria-label={canRemove ? m.assistants_avatar_replace() : m.assistants_avatar_upload()}
			title={canRemove ? m.assistants_avatar_replace() : m.assistants_avatar_upload()}
			class="focus-visible:ring-ring pointer-coarse:text-muted-foreground pointer-coarse:hover:text-foreground flex h-6 w-6 items-center justify-center rounded-full text-white transition-colors hover:text-white/80 focus:outline-none focus-visible:ring-2 disabled:cursor-wait pointer-coarse:h-11 pointer-coarse:w-11"
		>
			{#if busy}
				<Spinner class="h-4 w-4" />
			{:else}
				<Camera class="h-4 w-4" aria-hidden="true" />
			{/if}
		</button>
		{#if canRemove}
			<button
				type="button"
				onclick={() => onremove?.()}
				disabled={busy || disabled}
				aria-label={m.assistants_avatar_remove()}
				title={m.assistants_avatar_remove()}
				class="focus-visible:ring-ring hover:text-destructive pointer-coarse:text-muted-foreground pointer-coarse:hover:text-destructive flex h-6 w-6 items-center justify-center rounded-full text-white transition-colors focus:outline-none focus-visible:ring-2 disabled:cursor-wait pointer-coarse:h-11 pointer-coarse:w-11"
			>
				<Trash2 class="h-4 w-4" aria-hidden="true" />
			</button>
		{/if}
	</div>

	<input
		bind:this={fileInput}
		type="file"
		accept={AVATAR_ACCEPT}
		class="hidden"
		onchange={handleInputChange}
		aria-label={m.assistants_avatar_upload()}
	/>
</div>
