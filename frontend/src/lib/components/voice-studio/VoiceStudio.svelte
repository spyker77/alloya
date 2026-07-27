<script lang="ts">
	import { onDestroy } from 'svelte';
	import { Pencil, Play } from 'lucide-svelte';
	import { VoiceOrb } from '$lib/components/ui/voice-orb';
	import { Equalizer } from '$lib/components/ui/equalizer';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Textarea } from '$lib/components/ui/textarea';
	import { FEMININE_VOICES, MASCULINE_VOICES, type VoiceType } from '$lib/constants';
	import {
		compatibleAmpluaFor,
		defaultAmpluaForVoice,
		isAmpluaCompatible,
		type YandexAmpluaType
	} from '$lib/data/voice-amplua';
	import { ampluaLabel, voiceLabel } from '$lib/i18n/lookups-dashboard';
	import * as m from '$lib/i18n/messages-dashboard';
	import { cn } from '$lib/utils';
	import { VoicePreview, voiceKey } from '$lib/utils/voice-preview.svelte';

	interface Props {
		voice: VoiceType;
		amplua: YandexAmpluaType;
		greeting?: string;
		disabled?: boolean;
	}

	let { voice = $bindable(), amplua = $bindable(), greeting = '', disabled = false }: Props = $props();

	const preview = new VoicePreview();
	onDestroy(() => preview.destroy());

	const PREVIEW_MAX = 250; // matches backend MAX_PREVIEW_CHARS — Yandex TTS rejects >250 chars
	let phrase = $state('');
	let phraseTouched = $state(false);
	$effect(() => {
		if (!phraseTouched) phrase = greeting.trim().slice(0, PREVIEW_MAX);
	});
	const previewText = $derived(phrase.trim() || undefined);

	const groups = [
		{ label: m.assistants_voicestudio_feminine(), voices: FEMININE_VOICES },
		{ label: m.assistants_voicestudio_masculine(), voices: MASCULINE_VOICES }
	];

	const selectedKey = $derived(voiceKey(voice, amplua, previewText));
	const orbPlaying = $derived(preview.playingKey === selectedKey);
	const orbLoading = $derived(preview.loadingKey === selectedKey);

	function selectVoice(next: VoiceType) {
		if (disabled) return;
		if (voice === next) return void preview.toggle(voice, amplua, previewText); // re-click the active voice → stop/replay
		voice = next;
		if (!isAmpluaCompatible(next, amplua)) amplua = defaultAmpluaForVoice(next);
		void preview.play(voice, amplua, previewText);
	}

	function selectAmplua(next: YandexAmpluaType) {
		if (disabled) return;
		if (amplua === next) return void preview.toggle(voice, amplua, previewText); // re-click the active amplua → stop/replay
		amplua = next;
		void preview.play(voice, amplua, previewText);
	}

	const isVoiceBusy = (v: VoiceType) => preview.playingKey?.startsWith(`${v}:`) ?? false;
	const isVoiceLoading = (v: VoiceType) => preview.loadingKey?.startsWith(`${v}:`) ?? false;
</script>

<div class="space-y-5">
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
				<!-- always-subtle tap cue (touch-friendly); the orb pulses while loading, is bare while speaking -->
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
					bind:value={phrase}
					oninput={() => (phraseTouched = true)}
					maxlength={PREVIEW_MAX}
					rows={1}
					autoResize
					placeholder={m.assistants_voicestudio_phraseplaceholder()}
					{disabled}
					aria-label={m.assistants_voicestudio_phraselabel()}
					class="text-foreground/85 placeholder:text-muted-foreground/50 hover:bg-muted/40 focus:bg-muted/20 resize-none rounded-xl border-0 bg-transparent px-8 py-1.5 text-center text-base leading-relaxed shadow-none transition-colors focus-visible:ring-0"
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
						class={cn(
							'card-interactive flex items-center gap-2 rounded-lg border px-3 py-2 text-left text-sm disabled:opacity-60',
							active ? 'border-primary bg-primary/10 text-primary shadow-soft' : 'border-border hover:bg-muted/60'
						)}
					>
						<span class="truncate">{voiceLabel(v)}</span>
						{#if isVoiceLoading(v)}
							<Spinner size="sm" class="text-primary ml-auto shrink-0" />
						{:else if isVoiceBusy(v)}
							<Equalizer class="ml-auto shrink-0" />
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
					class={cn(
						'card-interactive rounded-lg border px-3 py-2 text-sm disabled:opacity-60',
						active ? 'border-primary bg-primary/10 text-primary shadow-soft' : 'border-border hover:bg-muted/60'
					)}
				>
					{ampluaLabel(a)}
				</button>
			{/each}
		</div>
	</div>
</div>
