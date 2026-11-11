<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { listVoices } from '#lib/api/generated/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Check, Pencil, Play } from '@lucide/svelte';
	import { VoiceOrb } from '#lib/components/ui/voice-orb/index.js';
	import { Equalizer } from '#lib/components/ui/equalizer/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { FEMININE_VOICES, MASCULINE_VOICES, type VoiceType } from '#lib/constants.js';
	import {
		compatibleAmpluaFor,
		defaultAmpluaForVoice,
		isAmpluaCompatible,
		type YandexAmpluaType
	} from '#lib/data/voice-amplua.js';
	import { ampluaLabel, voiceLabel } from '#lib/i18n/lookups-dashboard.js';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { cn } from '#lib/utils/index.js';
	import { VoicePreview, voiceKey } from '#lib/utils/voice-preview.svelte.js';

	interface Props {
		voice: VoiceType;
		amplua: YandexAmpluaType;
		greeting?: string;
		disabled?: boolean;
	}

	let { voice = $bindable(), amplua = $bindable(), greeting = $bindable(''), disabled = false }: Props = $props();

	const preview = new VoicePreview();
	const catalog = createResource((signal) => listVoices({ signal, throwOnError: true }));
	onMount(() => void catalog.run());
	onDestroy(() => {
		preview.destroy();
		catalog.reset();
	});

	$effect(() => {
		if (disabled) preview.stop();
	});

	const PREVIEW_MAX = 250;
	const previewText = $derived(greeting.trim().slice(0, PREVIEW_MAX) || undefined);

	const groups = $derived([
		{ label: m.assistants_voicestudio_feminine(), voices: FEMININE_VOICES.filter((v) => catalog.data?.includes(v)) },
		{ label: m.assistants_voicestudio_masculine(), voices: MASCULINE_VOICES.filter((v) => catalog.data?.includes(v)) }
	]);

	const selectedKey = $derived(voiceKey(voice, amplua, previewText));
	const orbPlaying = $derived(preview.playingKey === selectedKey);
	const orbLoading = $derived(preview.loadingKey === selectedKey);

	function selectVoice(next: VoiceType) {
		if (disabled) return;
		if (voice === next) return void preview.toggle(voice, amplua, previewText);
		voice = next;
		if (!isAmpluaCompatible(next, amplua)) amplua = defaultAmpluaForVoice(next);
		void preview.play(voice, amplua, previewText);
	}

	function selectAmplua(next: YandexAmpluaType) {
		if (disabled) return;
		if (amplua === next) return void preview.toggle(voice, amplua, previewText);
		amplua = next;
		void preview.play(voice, amplua, previewText);
	}

	const isVoiceBusy = (v: VoiceType) => preview.playingKey?.startsWith(`${v}:`) ?? false;
	const isVoiceLoading = (v: VoiceType) => preview.loadingKey?.startsWith(`${v}:`) ?? false;
</script>

<div class="space-y-5">
	{#if catalog.error}
		<LoadError message={catalog.error} onRetry={() => void catalog.run()} retrying={catalog.isLoading} />
	{:else if catalog.isLoading}
		<Spinner size="sm" />
	{/if}
	<div class="flex flex-col items-center gap-1 pt-2 pb-4">
		<button
			type="button"
			onclick={() => !disabled && preview.toggle(voice, amplua, previewText)}
			{disabled}
			class={cn(
				'group focus-visible:ring-ring focus-visible:ring-offset-background relative grid h-56 w-56 max-w-full place-items-center rounded-full transition-transform hover:scale-[1.03] focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none active:scale-[0.98] disabled:opacity-60',
				orbLoading && 'animate-pulse'
			)}
			aria-label={m.assistants_voicestudio_play({ name: voiceLabel(voice) })}
		>
			<VoiceOrb class="absolute inset-0" amplitude={preview.amplitude} scale={0.55} />
			{#if !orbPlaying && !orbLoading}
				<Play
					class="text-foreground/80 relative ml-0.5 h-7 w-7 opacity-40 drop-shadow transition-opacity group-hover:opacity-80 group-active:opacity-100"
					aria-hidden="true"
				/>
			{/if}
		</button>
		{#if preview.errorKey}
			<p class="text-error-700 text-xs">{m.assistants_voicestudio_error()}</p>
		{/if}

		<div class="mx-auto w-full max-w-md">
			<p class="text-muted-foreground mb-1 text-center text-xs">{m.assistants_voicestudio_caption()}</p>
			<div class="group relative">
				<Textarea
					id="voice-phrase"
					bind:value={greeting}
					rows={1}
					autoResize
					placeholder={m.assistants_voicestudio_phraseplaceholder()}
					{disabled}
					aria-label={m.assistants_voicestudio_phraselabel()}
					class="text-foreground/85 placeholder:text-muted-foreground/50 hover:bg-muted/40 focus:bg-muted/20 resize-none border-0 bg-transparent px-8 py-1.5 text-center text-base leading-relaxed shadow-none transition-colors focus-visible:ring-0"
				/>
				<Pencil
					class="text-muted-foreground/40 group-hover:text-muted-foreground/70 pointer-events-none absolute top-2 right-2.5 h-3.5 w-3.5 transition-colors"
					aria-hidden="true"
				/>
			</div>
		</div>
	</div>

	{#each groups as group (group.label)}
		<div>
			<div class="text-muted-foreground mb-2 text-xs font-medium tracking-wide uppercase">{group.label}</div>
			<div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
				{#each group.voices as v (v)}
					{@const active = voice === v}
					<button
						type="button"
						onclick={() => selectVoice(v)}
						{disabled}
						aria-pressed={active}
						class="selection-surface flex min-w-0 items-center gap-2 rounded-full px-3 py-2 text-left text-sm"
					>
						<span class="truncate">{voiceLabel(v)}</span>
						{#if isVoiceLoading(v)}
							<Spinner size="sm" class="text-primary ml-auto shrink-0" />
						{:else if isVoiceBusy(v)}
							<Equalizer class="ml-auto shrink-0" />
						{:else if active}
							<Check class="text-primary ml-auto h-4 w-4 shrink-0" aria-hidden="true" />
						{/if}
					</button>
				{/each}
			</div>
		</div>
	{/each}

	<div>
		<div class="text-muted-foreground mb-2 text-xs font-medium tracking-wide uppercase">
			{m.assistants_voicestudio_persona()}
		</div>
		<div class="flex flex-wrap gap-2">
			{#each compatibleAmpluaFor(voice) as a (a)}
				{@const active = amplua === a}
				<button
					type="button"
					onclick={() => selectAmplua(a)}
					{disabled}
					aria-pressed={active}
					class="selection-surface flex items-center gap-2 rounded-full px-3 py-2 text-sm"
				>
					{ampluaLabel(a)}
					<Check class="text-primary h-4 w-4 shrink-0 {active ? '' : 'invisible'}" aria-hidden="true" />
				</button>
			{/each}
		</div>
	</div>
</div>
