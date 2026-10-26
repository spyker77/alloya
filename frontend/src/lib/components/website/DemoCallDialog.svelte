<script lang="ts" module>
	import { motionMs, prefersReducedMotion } from '#lib/motion.js';
	import { Speaker } from '#lib/constants.js';
	import type { SpeakerType } from '#lib/constants.js';
	import type { MoodPointResponse as MoodPoint } from '#lib/api/generated/index.js';

	export type DemoCallStep = 'idle' | 'ringing' | 'connected' | 'ended' | 'error';

	export interface DemoTranscriptMessage {
		speaker: SpeakerType;
		content: string;
		interrupted?: boolean;
		sequence?: number | null;
		created_at?: string | null;
	}

	export interface DemoCallState {
		step: DemoCallStep;
		errorMessage: string;
		transcriptUnavailable: boolean;
		messages: DemoTranscriptMessage[];
		moodPoints: MoodPoint[];
		summary: string | null;
		sentiment: string | null;
		sentimentScore: number | null;
	}
</script>

<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mWebsite from '#lib/i18n/messages-website.js';
	const m = { ...mShared, ...mWebsite };
	import { Button } from '#lib/components/ui/button/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { MessageList } from '#lib/components/ui/message-list/index.js';
	import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';
	import { MoodSection } from '#lib/components/ui/mood-section/index.js';
	import { SummarySection } from '#lib/components/ui/summary-section/index.js';
	import { PhoneCall, CircleAlert, MessageSquare, X } from '@lucide/svelte';
	import { fade } from 'svelte/transition';
	import { cubicOut } from 'svelte/easing';
	import { buildMoodSyncData, formatMessageTime, groupPositions, speakerRole } from '#lib/utils/index.js';

	interface Props {
		callState: DemoCallState;
		open?: boolean;
		onOpenChange?: (open: boolean) => void;
	}

	let { callState, open = $bindable(false), onOpenChange }: Props = $props();

	let messageListRef: ReturnType<typeof MessageList> | null = $state(null);
	let activeMessageIndex = $state(-1);
	const isSyncEnabled = $derived(
		callState.step === 'ended' && callState.moodPoints.length > 0 && callState.messages.length > 1
	);

	const messagePositions = $derived(groupPositions(callState.messages, (msg) => msg.speaker));
	const awaitingSpeech = $derived(callState.step === 'connected' && callState.messages.length === 0);

	const callerToMsgIndex = $derived.by((): number[] => {
		const indices: number[] = [];
		for (let i = 0; i < callState.messages.length; i++) {
			if (callState.messages[i].speaker === Speaker.CALLER) indices.push(i);
		}
		return indices;
	});

	const moodSyncData = $derived.by((): { points: MoodPoint[]; fractions: number[] } | undefined => {
		if (!isSyncEnabled || callState.messages.length < 2) return undefined;
		const maxIdx = callState.messages.length - 1;
		return buildMoodSyncData(callState.moodPoints, (p) => {
			const msgIdx = callerToMsgIndex[p.caller_turn_index];
			return msgIdx === undefined ? NaN : msgIdx / maxIdx;
		});
	});

	const moodProgress = $derived.by(() => {
		if (!isSyncEnabled || activeMessageIndex < 0 || callState.messages.length < 2) return -1;
		return activeMessageIndex / (callState.messages.length - 1);
	});

	function handleMoodSeek(fraction: number) {
		if (!isSyncEnabled) return;
		const targetIndex = Math.round(fraction * (callState.messages.length - 1));
		activeMessageIndex = targetIndex;
		messageListRef?.scrollToIndex(targetIndex);
	}

	function handleMessageClick(index: number) {
		if (!isSyncEnabled) return;
		activeMessageIndex = index;
	}

	function handleReset() {
		activeMessageIndex = -1;
		open = false;
		onOpenChange?.(false);
	}
</script>

<Dialog
	bind:open
	title={m.website_testcall_dialog_title()}
	showHeader={false}
	class="flex max-w-lg flex-col overflow-hidden p-0 sm:max-w-xl"
	{onOpenChange}
>
	{@const hasConversation =
		callState.step === 'connected' || callState.step === 'ended' || callState.transcriptUnavailable}
	<div
		class="grid shrink-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 px-5 py-3 @sm:grid-cols-[minmax(0,1fr)_auto_auto]"
	>
		<div class="flex items-center gap-2 text-sm whitespace-nowrap" role="status">
			{#if hasConversation}
				<span
					class="size-2 shrink-0 rounded-full"
					class:bg-success={callState.step === 'connected' && !awaitingSpeech && !callState.transcriptUnavailable}
					class:bg-muted-foreground={callState.step === 'ended' || (awaitingSpeech && !callState.transcriptUnavailable)}
					class:bg-warning={callState.transcriptUnavailable && callState.step !== 'ended'}
					aria-hidden="true"
				></span>
				<span class:text-muted-foreground={callState.step === 'ended'}>
					{callState.step === 'ended'
						? m.website_testcall_callended()
						: callState.transcriptUnavailable
							? m.website_testcall_connectionlost()
							: awaitingSpeech
								? m.website_testcall_dialog_title()
								: m.website_testcall_livelabel()}
				</span>
			{:else}
				<span>{m.website_testcall_dialog_title()}</span>
			{/if}
		</div>
		<Button
			variant="ghost"
			size="icon"
			onclick={handleReset}
			aria-label={m.common_close()}
			class="col-start-2 row-start-1 @sm:col-start-3"
		>
			<X class="size-4" />
		</Button>
		{#if hasConversation && callState.messages.length > 0}
			<div
				class="text-muted-foreground col-span-2 row-start-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs @sm:col-span-1 @sm:col-start-2 @sm:row-start-1"
			>
				<span class="flex items-center gap-1.5"
					><span class="bg-primary size-2 rounded-full" aria-hidden="true"></span>{m.website_testcall_you()}</span
				>
				<span class="flex items-center gap-1.5"
					><span class="bg-muted border-border size-2 rounded-full border" aria-hidden="true"
					></span>{m.website_testcall_assistant()}</span
				>
				{#if callState.messages.some((message) => message.speaker === Speaker.OPERATOR)}
					<span class="flex items-center gap-1.5"
						><span class="bg-accent size-2 rounded-full" aria-hidden="true"></span>{m.website_testcall_human()}</span
					>
				{/if}
			</div>
		{/if}
	</div>

	{#if hasConversation}
		{#if callState.transcriptUnavailable}
			<div class="border-border shrink-0 border-t px-5 py-3 text-sm" role="alert">
				<p>{m.website_testcall_nolivetranscript()}</p>
				{#if callState.step !== 'ended'}
					<p class="text-muted-foreground mt-1">{m.website_testcall_connectionhint()}</p>
				{/if}
			</div>
		{/if}
		<MessageList bind:this={messageListRef} messages={callState.messages}>
			{#if callState.messages.length === 0 && !callState.transcriptUnavailable}
				<div class="text-muted-foreground flex flex-col items-center gap-4 px-5 py-10 text-center">
					<MessageSquare class="size-10 opacity-50" strokeWidth={1.5} aria-hidden="true" />
					<p class="text-sm">
						{callState.step === 'ended' ? m.website_testcall_emptyended() : m.website_testcall_empty()}
					</p>
				</div>
			{:else if callState.messages.length > 0}
				<div class="space-y-2 px-5 pt-2 pb-5 text-left">
					{#each callState.messages as message, index (index)}
						{@const position = messagePositions[index]}
						<div data-message-index={index}>
							<ChatBubble
								content={message.content}
								interrupted={message.interrupted}
								role={speakerRole(message.speaker)}
								isFirstInGroup={position.isFirstInGroup}
								isLastInGroup={position.isLastInGroup}
								timestamp={message.created_at ? formatMessageTime(message.created_at) : undefined}
								active={isSyncEnabled && activeMessageIndex === index}
								onclick={isSyncEnabled ? () => handleMessageClick(index) : undefined}
								class={position.isFirstInGroup && index !== 0 ? 'mt-4' : ''}
							/>
						</div>
					{/each}
				</div>
			{/if}
			{#if callState.step === 'ended' && callState.summary}
				<div
					transition:fade={{
						duration: prefersReducedMotion.current ? 0 : motionMs('--motion-slow', 300),
						easing: cubicOut
					}}
				>
					<SummarySection summary={callState.summary} class="border-border border-t px-5 py-5 wrap-anywhere" />
				</div>
			{/if}
			{#if callState.moodPoints.length > 0}
				<div
					transition:fade={{
						duration: prefersReducedMotion.current ? 0 : motionMs('--motion-slow', 300),
						easing: cubicOut
					}}
				>
					<MoodSection
						points={isSyncEnabled ? (moodSyncData?.points ?? []) : callState.moodPoints}
						sentiment={callState.sentiment}
						sentimentScore={callState.sentimentScore}
						progress={isSyncEnabled ? moodProgress : -1}
						timeFractions={isSyncEnabled && moodSyncData ? moodSyncData.fractions : undefined}
						step={1 / Math.max(1, callState.messages.length - 1)}
						onseek={isSyncEnabled ? handleMoodSeek : undefined}
						class="border-border border-t px-5 py-5"
					/>
				</div>
			{/if}
		</MessageList>
	{:else if callState.step === 'ringing' || callState.step === 'error'}
		<div class="min-h-0 overflow-y-auto px-5 pt-4 pb-8 text-center">
			<div class="flex flex-col items-center gap-5">
				{#if callState.step === 'ringing'}
					<div class="bg-primary relative flex size-16 shrink-0 items-center justify-center rounded-full">
						<PhoneCall class="size-7 text-white" aria-hidden="true" />
						<div
							class="bg-primary/40 absolute inset-0 rounded-full motion-safe:[animation:var(--animate-ringing-pulse)]"
						></div>
					</div>
				{:else}
					<div class="bg-error/10 flex size-16 shrink-0 items-center justify-center rounded-full">
						<CircleAlert class="text-error-700 size-8" aria-hidden="true" />
					</div>
				{/if}
				<div role={callState.step === 'error' ? 'alert' : 'status'}>
					<p class="text-lg font-semibold">
						{callState.step === 'ringing' ? m.website_testcall_success() : m.website_testcall_errortitle()}
					</p>
					<p class="text-muted-foreground mt-2 text-sm leading-relaxed wrap-anywhere">
						{callState.step === 'ringing' ? m.website_testcall_successsubtext() : callState.errorMessage}
					</p>
				</div>
				<Button variant="link" onclick={handleReset} class="h-auto min-h-9 whitespace-normal pointer-coarse:min-h-11">
					{callState.step === 'ringing' ? m.website_testcall_didntring() : m.website_testcall_tryagain()}
				</Button>
			</div>
		</div>
	{/if}
</Dialog>
