<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import type { AssistantResponse as Assistant, PhoneNumberResponse as PhoneNumber } from '#lib/api/generated/index.js';
	import type { IconComponent } from '#lib/types.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { ArrowRight, ChevronLeft, Radio, PhoneForwarded, Cable } from '@lucide/svelte';
	import RentalDialog from './RentalDialog.svelte';
	import ByocForwardingDialog from './ByocForwardingDialog.svelte';
	import ByocSipDialog from './ByocSipDialog.svelte';

	type Step = 'goal' | 'connect' | 'rental' | 'forwarding' | 'sip';

	interface Props {
		open?: boolean;
		embedded?: boolean;
		initialStep?: Step;
		assistants: Assistant[];
		onAttached: (phone: PhoneNumber) => void;
		onClose?: () => void;
	}

	let { open = false, embedded = false, initialStep = 'goal', assistants, onAttached, onClose }: Props = $props();

	let step = $state<Step>('goal');
	let busy = $state(false);

	let wasOpen = $state(false);
	$effect(() => {
		if (!embedded) {
			if (open && !wasOpen) step = initialStep;
			wasOpen = open;
		}
	});

	const titles: Record<Step, string> = {
		goal: m.settings_addnumber_goal_title(),
		connect: m.settings_addnumber_connect_title(),
		rental: m.settings_phonenumber_addrented(),
		forwarding: m.settings_phonenumber_addforwarding(),
		sip: m.settings_phonenumber_addbyoc()
	};
	const parent: Partial<Record<Step, Step>> = {
		connect: 'goal',
		rental: 'goal',
		forwarding: 'connect',
		sip: 'connect'
	};
	const canBack = $derived(step !== 'goal' && !busy);
	const wide = $derived(step === 'goal' || step === 'connect');

	function back() {
		const p = parent[step];
		if (p) step = p;
	}
	function handleAttached(phone: PhoneNumber) {
		onAttached(phone);
	}
</script>

{#snippet choice(icon: IconComponent, title: string, desc: string, onclick: () => void, primary = false)}
	{@const Icon = icon}
	<button
		type="button"
		{onclick}
		aria-label={title}
		class="group focus-visible:ring-primary duration-fast flex flex-col items-start gap-3 rounded-lg border-2 p-4 text-left transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none {primary
			? 'border-primary/40 hover:border-primary hover:bg-primary/5'
			: 'border-border hover:border-foreground/30 hover:bg-muted/30'}"
	>
		<div class="rounded-full p-2 {primary ? 'bg-primary/10 text-primary' : 'bg-muted text-muted-foreground'}">
			<Icon class="h-5 w-5" strokeWidth={2} aria-hidden="true" />
		</div>
		<div class="flex-1">
			<div class="flex items-center gap-1.5 font-semibold">
				{title}
				<ArrowRight
					class="h-4 w-4 transition-transform group-hover:translate-x-0.5"
					strokeWidth={2}
					aria-hidden="true"
				/>
			</div>
			<p class="text-muted-foreground mt-1 text-sm">{desc}</p>
		</div>
	</button>
{/snippet}

{#snippet shell()}
	{#if step === 'goal'}
		<div class="grid gap-3 @xl:grid-cols-2">
			{@render choice(
				Radio,
				m.settings_addnumber_goal_new(),
				m.settings_addnumber_goal_new_desc(),
				() => (step = 'rental'),
				true
			)}
			{@render choice(
				PhoneForwarded,
				m.settings_addnumber_goal_have(),
				m.settings_addnumber_goal_have_desc(),
				() => (step = 'connect')
			)}
		</div>
	{:else if step === 'connect'}
		<div class="grid gap-3 @xl:grid-cols-2">
			{@render choice(
				PhoneForwarded,
				m.settings_phonenumber_addforwarding(),
				m.settings_phonefwd_descshort(),
				() => (step = 'forwarding'),
				true
			)}
			{@render choice(Cable, m.settings_phonenumber_addbyoc(), m.settings_phonebyoc_descshort(), () => (step = 'sip'))}
		</div>
	{:else if step === 'rental'}
		<RentalDialog embedded open={true} {assistants} onAttached={handleAttached} onClose={() => onClose?.()} bind:busy />
	{:else if step === 'forwarding'}
		<ByocForwardingDialog
			embedded
			open={true}
			{assistants}
			onAttached={handleAttached}
			onClose={() => onClose?.()}
			bind:busy
		/>
	{:else if step === 'sip'}
		<ByocSipDialog
			embedded
			open={true}
			{assistants}
			onAttached={handleAttached}
			onClose={() => onClose?.()}
			bind:busy
		/>
	{/if}
{/snippet}

{#if embedded}
	<div>
		{#if canBack}
			<button
				type="button"
				onclick={back}
				aria-label={m.settings_addnumber_back()}
				class="text-muted-foreground hover:text-foreground focus-visible:ring-primary mb-4 -ml-1 inline-flex items-center gap-1 rounded text-sm font-medium transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none"
			>
				<ChevronLeft class="h-4 w-4" strokeWidth={2} aria-hidden="true" />
				{m.settings_addnumber_back()}
			</button>
		{/if}
		{@render shell()}
	</div>
{:else}
	<Dialog
		{open}
		dismissible={!busy}
		title={titles[step]}
		onBack={canBack ? back : undefined}
		backLabel={m.settings_addnumber_back()}
		class={wide ? 'max-w-2xl' : ''}
		onOpenChange={(v) => {
			if (!v) onClose?.();
		}}
	>
		{@render shell()}
	</Dialog>
{/if}
