<script lang="ts">
	import { onMount } from 'svelte';
	import { Card, CardContent, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { MoodSection } from '#lib/components/ui/mood-section/index.js';
	import { RecordingSection } from '#lib/components/ui/recording-section/index.js';
	import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';
	import { MessageList } from '#lib/components/ui/message-list/index.js';
	import { HandoverDivider } from '#lib/components/ui/handover-divider/index.js';
	import DemoCallDialog from '#lib/components/website/DemoCallDialog.svelte';
	import { Speaker } from '#lib/constants.js';
	import { buildMoodSyncData, findActiveMessageIndex } from '#lib/utils/conversation.js';

	const DURATION = 36;
	const MESSAGES = [
		{ speaker: Speaker.ASSISTANT, content: 'Здравствуйте! Чем могу помочь?', at: 0 },
		{ speaker: Speaker.CALLER, content: 'Мне второй раз переносят доставку. Когда привезут заказ?', at: 5 },
		{ speaker: Speaker.ASSISTANT, content: 'Понимаю. Проверю время доставки по вашему заказу.', at: 10 },
		{ speaker: Speaker.CALLER, content: 'Спасибо. Мне важно получить его сегодня.', at: 16 },
		{ speaker: Speaker.ASSISTANT, content: 'В заказе указано: сегодня, с четырёх до шести.', at: 21 },
		{ speaker: Speaker.CALLER, content: 'Отлично, это подходит. Спасибо за помощь!', at: 27 },
		{ speaker: Speaker.ASSISTANT, content: 'Пожалуйста. Хорошего дня!', at: 31 }
	];
	const PEAKS = Array.from({ length: DURATION * 10 }, (_, index) =>
		MESSAGES.some((message) => index >= message.at * 10 && index < message.at * 10 + 2) ? 0.5 : 0
	);
	const CASES = [
		{ value: 'ordinary', label: 'Разговор с паузами' },
		{ value: 'single', label: 'Одна оценка' },
		{ value: 'empty', label: 'Без оценок' },
		{ value: 'handoff', label: 'Перевод человеку' },
		{ value: 'long', label: 'Длинная расшифровка' }
	];
	let selected = $state('ordinary');
	let demoOpen = $state(false);
	let audioUrl = $state('');
	let currentTime = $state(0);
	let loaded = $state(false);
	let player: ReturnType<typeof RecordingSection> | null = $state(null);
	let messageList: ReturnType<typeof MessageList> | null = $state(null);
	const messages = $derived(
		selected === 'long'
			? Array.from({ length: 35 }, (_, index) => ({
					...MESSAGES[index % MESSAGES.length],
					at: (index * DURATION) / 36
				}))
			: selected === 'handoff'
				? MESSAGES.slice(0, 5)
				: MESSAGES
	);
	const callers = $derived(
		messages.map((message, index) => (message.speaker === Speaker.CALLER ? index : -1)).filter((index) => index >= 0)
	);
	const points = $derived(
		selected === 'empty'
			? []
			: selected === 'single'
				? [{ caller_turn_index: 1, score: 0.1 }]
				: callers.map((_, index) => ({ caller_turn_index: index, score: [-0.6, 0.1, 0.65][index % 3] }))
	);
	const mood = $derived(buildMoodSyncData(points, (point) => messages[callers[point.caller_turn_index]].at / DURATION));
	const offsets = $derived(messages.map((message, index) => ({ index, offsetSeconds: message.at })));
	const active = $derived(
		selected === 'handoff' && currentTime >= 24 ? -1 : findActiveMessageIndex(offsets, currentTime)
	);

	function seek(seconds: number) {
		player?.seekTo(seconds);
	}

	$effect(() => {
		if (active >= 0 && !messageList?.getIsUserScrolledUp()) messageList?.scrollToIndex(active);
	});

	onMount(() => {
		const rate = 8000;
		const buffer = new ArrayBuffer(44 + DURATION * rate * 2);
		const view = new DataView(buffer);
		for (const [offset, text] of [
			[0, 'RIFF'],
			[8, 'WAVE'],
			[12, 'fmt '],
			[36, 'data']
		] as const) {
			for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
		}
		view.setUint32(4, buffer.byteLength - 8, true);
		view.setUint32(16, 16, true);
		view.setUint16(20, 1, true);
		view.setUint16(22, 1, true);
		view.setUint32(24, rate, true);
		view.setUint32(28, rate * 2, true);
		view.setUint16(32, 2, true);
		view.setUint16(34, 16, true);
		view.setUint32(40, buffer.byteLength - 44, true);
		for (const message of MESSAGES) {
			for (let i = 0; i < rate / 5; i++) {
				const sample = Math.sin((i * 2 * Math.PI * 440) / rate) * Math.sin((i * Math.PI) / (rate / 5)) * 1500;
				view.setInt16(44 + (message.at * rate + i) * 2, sample, true);
			}
		}
		const url = URL.createObjectURL(new Blob([buffer], { type: 'audio/wav' }));
		audioUrl = url;
		return () => URL.revokeObjectURL(url);
	});
</script>

<section id="mood-examples" class="scroll-mt-6 space-y-4">
	<h2 class="text-xl font-semibold">Настроение и запись</h2>
	<p class="text-muted-foreground max-w-2xl text-sm">
		Нажмите на график или реплику, запустите запись. Учебный звук — короткие сигналы, без речи и реальных звонков.
	</p>
	<div class="flex flex-wrap items-end gap-4">
		<Field label="Пример">
			{#snippet control(props)}
				<Select {...props} bind:value={selected} options={CASES} onchange={() => seek(0)} />
			{/snippet}
		</Field>
		<Button
			variant="outline"
			onclick={() => {
				demoOpen = true;
			}}>Открыть демо-диалог</Button
		>
	</div>
	<div class="grid items-start gap-4 @4xl:grid-cols-2">
		<Card>
			<CardHeader><CardTitle>О звонке</CardTitle></CardHeader>
			<CardContent class="space-y-6">
				<MoodSection
					points={mood?.points ?? []}
					timeFractions={mood?.fractions}
					endFraction={selected === 'handoff' ? 24 / DURATION : 1}
					progress={currentTime / DURATION}
					onseek={loaded ? (fraction) => seek(fraction * DURATION) : undefined}
				/>
				{#if audioUrl}
					<RecordingSection
						bind:this={player}
						bind:currentTime
						bind:isLoaded={loaded}
						{audioUrl}
						recordingDuration={DURATION}
						peaks={PEAKS}
					/>
				{/if}
			</CardContent>
		</Card>
		<Card>
			<CardHeader><CardTitle>Разговор</CardTitle></CardHeader>
			<CardContent>
				<MessageList bind:this={messageList} {messages} class="max-h-96">
					<div class="space-y-2 px-2 py-1">
						{#each messages as message, index (`${selected}-${index}`)}
							<div data-message-index={index}>
								<ChatBubble
									role={message.speaker}
									content={message.content}
									active={active === index}
									timestamp={`0:${String(Math.floor(message.at)).padStart(2, '0')}`}
									onclick={() => seek(message.at)}
								/>
							</div>
						{/each}
						{#if selected === 'handoff'}
							<HandoverDivider
								variant="human"
								target="Анна"
								note="Дальше запись продолжается без расшифровки"
								onseek={() => seek(24)}
							/>
						{/if}
					</div>
				</MessageList>
			</CardContent>
		</Card>
	</div>
	{#if demoOpen}
		<DemoCallDialog
			bind:open={demoOpen}
			callState={{
				step: 'ended',
				errorMessage: '',
				transcriptUnavailable: false,
				messages: messages.map((message) => ({
					...message,
					created_at: new Date(Date.UTC(2026, 9, 26, 12, 0, message.at)).toISOString()
				})),
				moodPoints: points,
				summary: null,
				sentiment: null,
				sentimentScore: null
			}}
		/>
	{/if}
</section>
