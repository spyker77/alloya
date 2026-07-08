<script lang="ts">
	import AvatarEditable from './avatar-editable.svelte';

	type Size = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

	interface Props {
		name: string;
		seed?: string;
		size?: Size;
		disabled?: boolean;
		file?: File | null;
	}

	let { name, seed, size = 'lg', disabled = false, file = $bindable(null) }: Props = $props();

	let previewUrl = $state<string | null>(null);

	function stage(next: File) {
		file = next;
		const reader = new FileReader();
		reader.onload = () => {
			// Ignore a stale read if the staged file was replaced/cleared while this one was decoding.
			if (file !== next) return;
			previewUrl = typeof reader.result === 'string' ? reader.result : null;
		};
		reader.onerror = () => {
			if (file === next) previewUrl = null;
		};
		reader.readAsDataURL(next);
	}

	function clear() {
		file = null;
		previewUrl = null;
	}
</script>

<AvatarEditable
	{name}
	{seed}
	{previewUrl}
	{size}
	{disabled}
	canRemove={Boolean(file)}
	onpick={stage}
	onremove={clear}
/>
