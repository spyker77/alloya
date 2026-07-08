<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import { toast } from 'svelte-sonner';
	import { getErrorMessage } from '$lib/utils';
	import { deleteAvatar, uploadAvatar } from '$lib/api/generated';
	import type { AssistantResponse as Assistant } from '$lib/api/generated';
	import AvatarEditable from './avatar-editable.svelte';

	type Size = 'xs' | 'sm' | 'md' | 'lg' | 'xl';

	interface Props {
		assistant: Assistant;
		onchange: (updated: Assistant) => void;
		size?: Size;
	}

	let { assistant, onchange, size = 'lg' }: Props = $props();

	let isUploading = $state(false);
	let isDeleting = $state(false);
	const busy = $derived(isUploading || isDeleting);
	const canRemove = $derived(Boolean(assistant.avatar_url));

	// Existing assistant → upload/delete hit the network immediately, keyed to its id.
	async function handlePick(file: File) {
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
		}
	}

	async function handleRemove() {
		if (!canRemove || isDeleting) return;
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
</script>

<AvatarEditable
	name={assistant.name}
	id={assistant.id}
	previewUrl={assistant.avatar_url}
	{size}
	{busy}
	{canRemove}
	onpick={handlePick}
	onremove={handleRemove}
/>
