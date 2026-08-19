<script lang="ts">
	import { cn } from '$lib/utils';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Upload } from 'lucide-svelte';
	import { validateFiles, type FileRejectionReason } from './file-drop-zone-helpers';

	interface Props {
		/** Comma-separated MIME/extension list, e.g. ".pdf,.png,.jpg" or "image/*". */
		accept: string;
		/** Display label shown in the drop zone. */
		label: string;
		/** Hint text shown below the label. */
		hint?: string;
		/** Message shown when a file's type isn't in `accept`. */
		rejectedText?: string;
		/** Max files per selection. Over the cap → the whole batch is rejected. */
		maxFiles?: number;
		/** Message shown when more than `maxFiles` are selected. */
		maxFilesText?: string;
		/** Max size per file, in bytes. */
		maxSize?: number;
		/** Message shown when a file exceeds `maxSize`. */
		maxSizeText?: string;
		/** Allow selecting/dropping more than one file at a time. */
		multiple?: boolean;
		/** `"lg"` gives the zone more presence — for pages where upload is the primary action. */
		size?: 'default' | 'lg';
		/** Fills the idle state with the muted surface, so the zone reads as an area rather than an outline. */
		filled?: boolean;
		/** Show error/invalid border. */
		invalid?: boolean;
		/** Active processing state — replaces the icon/label with a spinner + status copy. */
		loading?: boolean;
		/** Status copy shown while `loading` is true. */
		loadingText?: string;
		/** Native `capture` attribute — `"environment"` opens the rear camera on mobile. */
		capture?: 'environment' | 'user';
		/** Called with the accepted files. Single-file callers take `files[0]`. */
		onupload: (files: File[]) => void;
		class?: string;
	}

	let {
		accept,
		label,
		hint,
		rejectedText,
		maxFiles,
		maxFilesText,
		maxSize,
		maxSizeText,
		multiple = false,
		size = 'default',
		filled = false,
		invalid = false,
		loading = false,
		loadingText,
		capture,
		onupload,
		class: className
	}: Props = $props();

	let dragOver = $state(false);
	let rejection = $state<FileRejectionReason | null>(null);
	let fileInputRef = $state<HTMLInputElement | null>(null);
	// `dragleave` also fires when the cursor crosses onto a child element, so a plain
	// boolean flickers — track enter/leave depth and only clear at zero.
	let dragDepth = 0;

	const tileClass = $derived(size === 'lg' ? 'h-16 w-16 rounded-2xl' : 'h-12 w-12 rounded-xl');
	const iconClass = $derived(size === 'lg' ? 'h-8 w-8' : 'h-6 w-6');
	const labelClass = $derived(size === 'lg' ? 'text-base' : 'text-sm');
	const rejectionText = $derived(
		rejection === 'type'
			? rejectedText
			: rejection === 'size'
				? maxSizeText
				: rejection === 'count'
					? maxFilesText
					: undefined
	);

	function handleFiles(fileList: FileList | null) {
		if (!fileList || fileList.length === 0) return;
		const result = validateFiles(Array.from(fileList), { accept, maxSize, maxFiles });
		if (!result.ok) {
			rejection = result.reason;
			return;
		}
		rejection = null;
		onupload(result.files);
	}

	function handleDragEnter(e: DragEvent) {
		e.preventDefault();
		if (loading) return;
		dragDepth += 1;
		dragOver = true;
		rejection = null;
	}

	function handleDragOver(e: DragEvent) {
		// Required so the browser fires a `drop` event on this element.
		e.preventDefault();
	}

	function handleDragLeave() {
		dragDepth -= 1;
		if (dragDepth <= 0) {
			dragDepth = 0;
			dragOver = false;
		}
	}

	function handleDrop(e: DragEvent) {
		e.preventDefault();
		dragDepth = 0;
		dragOver = false;
		if (loading) return;
		handleFiles(e.dataTransfer?.files ?? null);
	}

	function activate() {
		if (loading) return;
		fileInputRef?.click();
	}
</script>

<button
	type="button"
	class={cn(
		'relative flex w-full flex-col items-center justify-center rounded-lg border-2 border-dashed text-center transition-colors',
		size === 'lg' ? 'p-8' : 'p-6',
		loading
			? 'border-muted-foreground/30 bg-muted/30 cursor-wait'
			: dragOver
				? 'border-primary bg-primary/5 cursor-copy'
				: invalid || rejection
					? 'border-destructive cursor-pointer'
					: cn('border-muted-foreground/25 hover:border-muted-foreground/50 cursor-pointer', filled && 'bg-muted/30'),
		className
	)}
	ondragenter={handleDragEnter}
	ondragover={handleDragOver}
	ondragleave={handleDragLeave}
	ondrop={handleDrop}
	onclick={activate}
	aria-label={label}
	aria-busy={loading || undefined}
	disabled={loading}
>
	{#if loading}
		<Spinner size="md" class="mb-3" />
		<p class="text-muted-foreground text-sm font-medium">{loadingText ?? label}</p>
	{:else if rejection && rejectionText}
		<div class={cn('bg-destructive/10 mb-3 flex items-center justify-center', tileClass)}>
			<Upload class={cn('text-error-700', iconClass)} strokeWidth={1.5} />
		</div>
		<p class={cn('text-error-700 font-medium', labelClass)}>{rejectionText}</p>
		{#if hint}
			<p class="text-muted-foreground mt-1 text-xs">{hint}</p>
		{/if}
	{:else}
		<div class={cn('bg-primary/15 mb-3 flex items-center justify-center', tileClass)}>
			<Upload class={cn('text-primary', iconClass)} strokeWidth={1.5} />
		</div>
		<p class={cn('text-foreground font-medium', labelClass)}>{label}</p>
		{#if hint}
			<p class="text-muted-foreground mt-1 text-xs">{hint}</p>
		{/if}
	{/if}
</button>
<input
	bind:this={fileInputRef}
	type="file"
	{accept}
	{multiple}
	{capture}
	onchange={(e) => handleFiles(e.currentTarget.files)}
	class="hidden"
	tabindex={-1}
	aria-hidden="true"
/>
