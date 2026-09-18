<script lang="ts" module>
	import { motionMs, prefersReducedMotion } from '$lib/motion';
	import { Speaker } from '$lib/constants';
	import type { SpeakerType } from '$lib/constants';
	import type { MoodPointResponse as MoodPoint } from '$lib/api/generated';

	export type DemoCallStep = 'idle' | 'ringing' | 'connected' | 'ended' | 'error';

	export interface DemoTranscriptMessage {
		speaker: SpeakerType;
		content: string;
		interrupted?: boolean;
		sequence?: number | null;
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
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mDashboard, ...mWebsite };
	import { Dialog } from '$lib/components/ui/dialog';
	import { MessageList } from '$lib/components/ui/message-list';
	import { ChatBubble } from '$lib/components/ui/chat-bubble';
	import { MoodSection } from '$lib/components/ui/mood-section';
	import { SummarySection } from '$lib/components/ui/summary-section';
	import { PhoneCall, CircleAlert, MessageSquare, X } from '@lucide/svelte';
	import { slide } from 'svelte/transition';
	import { cubicOut } from 'svelte/easing';
	import { buildMoodSyncData, groupPositions } from '$lib/utils';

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
			const msgIdx = callerToMsgIndex[p.caller_turn_index] ?? 0;
			return Math.min(msgIdx / maxIdx, 1);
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
	class="max-w-lg sm:max-w-xl"
	{onOpenChange}
>
	{#if callState.step === 'ringing'}
		<div class="relative flex flex-col items-center gap-4 py-6 text-center">
			<button
				type="button"
				onclick={handleReset}
				class="text-muted-foreground hover:bg-muted hover:text-foreground absolute top-0 right-0 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors pointer-coarse:h-11 pointer-coarse:w-11"
			>
				<X class="h-4 w-4" />
				<span class="sr-only">{m.common_close()}</span>
			</button>
			<div class="relative flex h-16 w-16 items-center justify-center">
				<div class="bg-primary flex h-16 w-16 items-center justify-center rounded-full">
					<PhoneCall class="h-7 w-7 text-white" aria-hidden="true" />
				</div>
				<div
					class="bg-primary/40 absolute inset-0 rounded-full motion-safe:[animation:var(--animate-ringing-pulse)]"
				></div>
			</div>
			<div>
				<p class="text-foreground text-lg font-semibold">{m.website_testcall_success()}</p>
				<p class="text-muted-foreground text-sm">{m.website_testcall_successsubtext()}</p>
			</div>
			<button
				type="button"
				onclick={handleReset}
				data-pressable
				class="text-muted-foreground hover:text-primary cursor-pointer text-sm transition-colors pointer-coarse:min-h-11"
			>
				{m.website_testcall_didntring()}
			</button>
		</div>
	{:else if callState.step === 'connected' || callState.step === 'ended'}
		<div class="-mx-6 -mt-6 -mb-6 flex max-h-[calc(90dvh-2px)] flex-col overflow-hidden">
			<div class="flex shrink-0 items-center justify-between px-5 py-3">
				<div class="flex items-center gap-2">
					{#if callState.step === 'connected'}
						<span class="relative flex h-2.5 w-2.5">
							<span
								class="bg-success absolute inline-flex h-full w-full rounded-full opacity-75 motion-safe:animate-ping"
							></span>
							<span class="bg-success relative inline-flex h-2.5 w-2.5 rounded-full"></span>
						</span>
						<span class="text-foreground text-sm font-medium">{m.website_testcall_livelabel()}</span>
					{:else}
						<span class="bg-muted-foreground/40 inline-flex h-2.5 w-2.5 rounded-full"></span>
						<span class="text-muted-foreground text-sm font-medium">{m.website_testcall_callended()}</span>
					{/if}
				</div>
				<div class="flex items-center gap-3">
					<div class="text-muted-foreground flex items-center gap-3 text-xs">
						<div class="flex items-center gap-1.5">
							<div class="bg-primary h-3 w-3 rounded-full"></div>
							<span>{m.calls_details_customer()}</span>
						</div>
						<div class="flex items-center gap-1.5">
							<div class="bg-muted border-border h-3 w-3 rounded-full border"></div>
							<span>{m.calls_details_aiassistant()}</span>
						</div>
					</div>
					<button
						type="button"
						onclick={handleReset}
						class="text-muted-foreground hover:bg-muted hover:text-foreground -mr-1 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors pointer-coarse:h-11 pointer-coarse:w-11"
					>
						<X class="h-4 w-4" />
						<span class="sr-only">{m.common_close()}</span>
					</button>
				</div>
			</div>

			<MessageList bind:this={messageListRef} messages={callState.messages} class="min-h-40">
				{#if callState.messages.length === 0}
					<div class="text-muted-foreground flex h-full flex-col items-center justify-center py-12 text-center">
						<MessageSquare class="mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
						<p class="text-sm">
							{callState.transcriptUnavailable
								? m.website_testcall_nolivetranscript()
								: m.calls_details_callinprogressdescription()}
						</p>
					</div>
				{:else}
					<div class="space-y-2 px-4 py-3 text-left">
						{#each callState.messages as message, index (index)}
							{@const position = messagePositions[index]}

							<div data-message-index={index}>
								<ChatBubble
									content={message.content}
									interrupted={message.interrupted}
									role={message.speaker === Speaker.CALLER ? 'caller' : 'assistant'}
									isFirstInGroup={position.isFirstInGroup}
									isLastInGroup={position.isLastInGroup}
									active={isSyncEnabled && activeMessageIndex === index}
									onclick={isSyncEnabled ? () => handleMessageClick(index) : undefined}
									class={position.isFirstInGroup && index !== 0 ? 'mt-3' : ''}
								/>
							</div>
						{/each}
					</div>
				{/if}
			</MessageList>

			{#if callState.step === 'ended' && callState.summary}
				<div
					transition:slide={{
						duration: prefersReducedMotion.current ? 0 : motionMs('--motion-slow', 300),
						easing: cubicOut
					}}
					class="shrink-0"
				>
					<SummarySection summary={callState.summary} class="border-border border-t px-5 pt-4 pb-3" />
				</div>
			{/if}

			{#if callState.moodPoints.length > 0}
				<div
					transition:slide={{
						duration: prefersReducedMotion.current ? 0 : motionMs('--motion-slow', 300),
						easing: cubicOut
					}}
					class="shrink-0"
				>
					<MoodSection
						points={isSyncEnabled && moodSyncData ? moodSyncData.points : callState.moodPoints}
						sentiment={callState.sentiment}
						sentimentScore={callState.sentimentScore}
						progress={isSyncEnabled ? moodProgress : -1}
						timeFractions={isSyncEnabled && moodSyncData ? moodSyncData.fractions : undefined}
						onseek={isSyncEnabled ? handleMoodSeek : undefined}
						class="border-border border-t px-5 pt-4 pb-3"
					/>
				</div>
			{/if}
		</div>
	{:else if callState.step === 'error'}
		<div class="relative flex flex-col items-center gap-4 py-6 text-center">
			<button
				type="button"
				onclick={handleReset}
				class="text-muted-foreground hover:bg-muted hover:text-foreground absolute top-0 right-0 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors pointer-coarse:h-11 pointer-coarse:w-11"
			>
				<X class="h-4 w-4" />
				<span class="sr-only">{m.common_close()}</span>
			</button>
			<div class="bg-error/10 flex h-16 w-16 items-center justify-center rounded-full">
				<CircleAlert class="text-error-700 h-8 w-8" aria-hidden="true" />
			</div>
			<div>
				<p class="text-foreground text-lg font-semibold">{m.website_testcall_errortitle()}</p>
				<p class="text-muted-foreground text-sm">{callState.errorMessage}</p>
			</div>
			<button
				type="button"
				onclick={handleReset}
				data-pressable
				class="text-primary cursor-pointer text-sm underline underline-offset-4 pointer-coarse:min-h-11"
			>
				{m.website_testcall_tryagain()}
			</button>
		</div>
	{/if}
</Dialog>
