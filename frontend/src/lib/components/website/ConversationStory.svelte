<script lang="ts">
	import { PhoneOutgoing, Check, CalendarDays } from '@lucide/svelte';
	import AloeHandsetIcon from '#lib/components/ui/logo/AloeHandsetIcon.svelte';
	import { motionMs, prefersReducedMotion } from '#lib/motion.js';
	import * as m from '#lib/i18n/messages-website.js';
	import type { gsap } from 'gsap';
	import type { ConversationExample } from '#lib/data/conversation-stories.js';

	let { example, image, featured }: { example: ConversationExample; image: string | null; featured: boolean } =
		$props();
	const variant = $derived(example.variant);
	const descriptionId = $props.id();
	let root: HTMLDivElement;
	let staticIllustration = $state(false);

	$effect(() => {
		if (prefersReducedMotion.current) return;
		if (typeof IntersectionObserver === 'undefined') {
			staticIllustration = true;
			return;
		}
		const host = root.closest('[data-story-card]') ?? root;
		const hover = matchMedia('(hover: hover) and (pointer: fine)');
		let disposed = false;
		let visible = false;
		let hovered = host.matches(':hover');
		let context: gsap.Context | undefined;
		let timeline: gsap.core.Timeline | undefined;
		const updatePlayback = () => {
			if (!timeline) return;
			if (!visible || document.hidden) {
				timeline.pause();
				return;
			}
			const expand = !hover.matches || hovered;
			timeline
				.timeScale(expand ? 1 : 2)
				.reversed(!expand)
				.paused(false);
		};
		const enter = () => {
			hovered = true;
			updatePlayback();
		};
		const leave = () => {
			hovered = false;
			updatePlayback();
		};
		const updatePointer = () => {
			hovered = host.matches(':hover');
			updatePlayback();
		};
		const stopObserving = () => {
			observer.disconnect();
			host.removeEventListener('pointerenter', enter);
			host.removeEventListener('pointerleave', leave);
			hover.removeEventListener('change', updatePointer);
			document.removeEventListener('visibilitychange', updatePlayback);
		};
		let observer = new IntersectionObserver(
			([entry]) => {
				if (!entry.isIntersecting) return;
				observer.disconnect();
				void import('gsap')
					.then(({ gsap }) => {
						if (disposed) return;
						context = gsap.context(() => {
							const beat = motionMs('--motion-entrance') / 1000;
							timeline = gsap.timeline({ paused: true, defaults: { ease: 'power3.inOut' } });
							timeline
								.fromTo('.scene-glow', { opacity: 0 }, { opacity: 1, duration: beat * 1.5 }, 0)
								.fromTo(
									'[data-story-start]',
									{ xPercent: 0, y: 0 },
									{ xPercent: variant === 'question' ? 1.5 : -1.5, y: -6, duration: beat * 1.5 },
									0
								)
								.fromTo(
									'[data-story-result]',
									{ y: variant === 'request' ? -56 : -24, opacity: 0 },
									{ y: 0, opacity: 1, duration: beat * 1.5 },
									0
								);
							if (root.querySelector('.scene-art, .key-placement'))
								timeline.fromTo(
									'.scene-art, .key-placement',
									{ xPercent: 0, yPercent: 0 },
									{ xPercent: 4, yPercent: -1, duration: beat * 1.5 },
									0
								);
							if (root.querySelector('[data-wave]'))
								timeline.fromTo(
									'[data-wave]',
									{ attr: { transform: 'translate(0 10) scale(1 0.75) translate(0 -10)' } },
									{
										attr: { transform: 'translate(0 10) scale(1 1) translate(0 -10)' },
										duration: beat * 0.75,
										stagger: beat / 10,
										ease: 'sine.out'
									},
									0
								);
							if (root.querySelector('.day-highlight'))
								timeline.fromTo(
									'.day-highlight',
									{ scale: 1 },
									{ scale: 1.12, duration: beat * 0.5, repeat: 1, yoyo: true, ease: 'sine.inOut' },
									beat * 0.5
								);
							if (root.querySelector('[data-result-accent]'))
								timeline.fromTo('[data-result-accent]', { opacity: 0 }, { opacity: 0.45, duration: beat }, beat * 0.5);
						}, root);
						hovered = host.matches(':hover');
						host.addEventListener('pointerenter', enter);
						host.addEventListener('pointerleave', leave);
						hover.addEventListener('change', updatePointer);
						observer = new IntersectionObserver(
							([entry]) => {
								visible = entry.isIntersecting && entry.intersectionRatio >= 0.35;
								updatePlayback();
							},
							{ threshold: 0.35 }
						);
						observer.observe(root);
						document.addEventListener('visibilitychange', updatePlayback);
					})
					.catch(() => {
						if (disposed) return;
						staticIllustration = true;
						stopObserving();
						context?.revert();
					});
			},
			{ rootMargin: '192px 0px' }
		);
		observer.observe(root);
		return () => {
			disposed = true;
			stopObserving();
			context?.revert();
		};
	});
</script>

{#snippet wave()}
	<svg viewBox="0 0 39 20" class="voice-wave" fill="none" aria-hidden="true">
		{#each [6, 12, 19, 9, 15, 7, 12] as height, i (i)}
			<path
				data-wave
				d={`M${3 + i * 5.5} ${(20 - height) / 2}v${height}`}
				stroke="currentColor"
				stroke-width="2.5"
				stroke-linecap="round"
			/>
		{/each}
	</svg>
{/snippet}

{#snippet check()}
	<svg width="16" height="16" viewBox="0 0 16 16" fill="none"
		><path
			d="M3 8l3 3 7-7"
			stroke="currentColor"
			stroke-width="1.6"
			stroke-linecap="round"
			stroke-linejoin="round"
		/></svg
	>
{/snippet}

<div
	bind:this={root}
	class="conversation-story"
	class:main-story={featured}
	class:static-illustration={staticIllustration}
	data-conversation-story={variant}
>
	<div class="illustration" aria-hidden="true">
		<div class="scene-glow"></div>
		{#if image}
			<div class="scene-art">
				<img src={image} width="1000" height="1000" alt="" loading="lazy" decoding="async" />
			</div>
		{/if}
		{#if example.variant === 'request'}
			<div data-story-start class="call-surface story-surface">
				<div class="call-header">
					<span class="brand-mark"><AloeHandsetIcon class="h-6 w-6" /></span>
					<div class="min-w-0">
						<p class="text-sm font-semibold">{m.website_workshop_connected()}</p>
						<p class="text-muted-foreground mt-0.5 text-xs">{m.website_workshop_incoming()}</p>
					</div>
					{@render wave()}
				</div>
				<div class="conversation">
					<p>{example.prompt()}</p>
				</div>
			</div>
			<div data-story-result class="request story-surface">
				<div data-result-accent class="result-accent"></div>
				<div class="request-label">
					<span class="result-mark">{@render check()}</span>{m.website_workshop_result()}
				</div>
				<p class="request-service">{example.title()}</p>
				<p class="request-detail">{example.detail()}</p>
			</div>
		{:else if variant === 'ready' || variant === 'outbound'}
			{#if variant === 'ready'}
				<div class="key-placement">
					<svg class="key-art" viewBox="0 0 130 180" fill="none">
						<defs>
							<linearGradient id={`${descriptionId}-metal`} x1="0" y1="0" x2="1" y2="0">
								<stop stop-color="var(--color-muted-foreground)" />
								<stop offset="0.4" stop-color="var(--color-primary-foreground)" />
								<stop offset="0.65" stop-color="var(--color-muted-foreground)" />
								<stop offset="1" stop-color="var(--color-primary-foreground)" />
							</linearGradient>
							<linearGradient id={`${descriptionId}-ceramic`} x1="0" y1="0" x2="1" y2="1">
								<stop stop-color="var(--color-primary-foreground)" />
								<stop offset="1" stop-color="var(--color-muted-foreground)" />
							</linearGradient>
						</defs>
						<circle cx="65" cy="29" r="19" stroke={`url(#${descriptionId}-metal)`} stroke-width="5" />
						<path
							d="M58 98V149L67 159L77 149V139L70 135L77 128V119L70 115L77 108V98Z"
							fill={`url(#${descriptionId}-metal)`}
						/>
						<path d="M65 111V147" stroke="var(--color-muted-foreground)" stroke-width="1.5" />
						<rect x="37" y="43" width="58" height="72" rx="23" fill={`url(#${descriptionId}-metal)`} />
						<rect x="38" y="40" width="54" height="71" rx="22" fill={`url(#${descriptionId}-ceramic)`} />
						<rect x="46" y="48" width="38" height="55" rx="16" class="key-inlay" />
						<path d="M59 68V63A6 6 0 0 1 71 63V68M58 68H72V79H58Z" class="key-lock" />
						<path d="M61 90H69" stroke="var(--color-primary)" stroke-width="2.5" stroke-linecap="round" />
					</svg>
				</div>
			{/if}
			<div data-story-start class="small-call story-surface">
				<span class="soft-icon"><PhoneOutgoing class="h-4 w-4" /></span><span>{m.website_workshop_outgoing()}</span
				>{@render wave()}
			</div>
			<div data-story-result class="outbound-result">
				<p class="outbound-prompt">{example.prompt()}</p>
				<div class="ready-result story-surface">
					<span class="result-mark">{@render check()}</span>
					<div>
						<p class="font-medium">{example.title()}</p>
						<p class="text-muted-foreground mt-1 text-xs">{example.detail()}</p>
					</div>
				</div>
			</div>
		{:else if variant === 'question'}
			<div class="question-stack">
				<div data-story-start class="question-bubble"><p>{example.prompt()}</p></div>
				<div data-story-result>
					<div class="answer-bubble story-surface">
						<div data-result-accent class="result-accent"></div>
						<span class="brand-mark"><AloeHandsetIcon class="h-5 w-5" /></span>
						<p>{example.title()}</p>
					</div>
					<div class="answer-source">
						<Check class="h-3.5 w-3.5" /><span>{example.detail()}</span>
					</div>
				</div>
			</div>
		{:else}
			<div data-story-start class="calendar-placement">
				<div class="calendar story-surface">
					<div class="calendar-heading"><CalendarDays class="h-4 w-4" /><span>{example.prompt()}</span></div>
					<div class="calendar-grid">
						{#each Array.from({ length: 14 }, (_, i) => i + 8) as day (day)}
							<span class:chosen={day === 18}
								>{#if day === 18}<span class="day-highlight"></span>{/if}<span class="relative">{day}</span></span
							>
						{/each}
					</div>
				</div>
			</div>
			<div data-story-result class="reminder-placement">
				<div class="reminder-result story-surface">
					<span class="soft-icon"><PhoneOutgoing class="h-4 w-4" /></span>
					<div>
						<p class="font-medium">{example.title()}</p>
						<p class="text-muted-foreground mt-1 text-xs">{example.detail()}</p>
					</div>
				</div>
			</div>
		{/if}
	</div>
	<p id={descriptionId} class="sr-only">{example.prompt()} {example.title()} {example.detail()}</p>
</div>

<style>
	.conversation-story {
		--request-offset: 1.5rem;
		container-type: inline-size;
		position: relative;
		width: 100%;
	}
	.illustration {
		position: relative;
		min-height: 230px;
		display: flex;
		flex-direction: column;
		justify-content: center;
		padding: 0.75rem 0;
		isolation: isolate;
	}
	.scene-glow {
		position: absolute;
		inset: -6% -4%;
		z-index: -1;
		pointer-events: none;
		background: radial-gradient(
			ellipse at 60% 45%,
			color-mix(in srgb, var(--color-primary) 16%, transparent),
			transparent 70%
		);
		opacity: 0;
	}

	.main-story {
		max-width: 600px;
		justify-self: center;
	}
	.main-story .illustration {
		min-height: 320px;
	}
	.result-accent {
		opacity: 0;
		position: absolute;
		inset: -1px;
		border: 1px solid var(--color-primary);
		border-radius: inherit;
		pointer-events: none;
	}

	.story-surface {
		background: var(--color-background);
		border: 1px solid var(--color-surface-border);
		border-radius: 1.25rem;
		box-shadow: var(--shadow-soft-sm);
	}
	.call-surface {
		position: relative;
		width: 72%;
		padding: 0.875rem 1rem;
		z-index: 2;
	}

	.call-header {
		display: flex;
		gap: 0.625rem;
		align-items: center;
	}
	.brand-mark {
		display: grid;
		place-items: center;
		width: 2.5rem;
		height: 2.5rem;
		flex-shrink: 0;
		background: var(--color-primary);
		color: var(--color-primary-foreground);
		border-radius: 0.875rem;
	}
	.voice-wave {
		width: 33px;
		height: 20px;
		color: var(--color-primary);
		flex-shrink: 0;
		margin-left: auto;
	}
	.conversation {
		margin-top: 0.75rem;
		font-size: 0.875rem;
		line-height: 1.5;
	}
	.request {
		position: relative;
		width: 70%;
		margin-left: var(--request-offset);
		margin-top: 1.25rem;
		padding: 0.875rem 1rem;
		z-index: 1;
	}

	.request-label {
		display: flex;
		align-items: center;
		gap: 0.5rem;
		font-size: 0.75rem;
		color: var(--color-muted-foreground);
	}
	.result-mark {
		display: grid;
		place-items: center;
		width: 1.5rem;
		height: 1.5rem;
		border-radius: 50%;
		color: var(--color-primary);
		background: color-mix(in srgb, var(--color-primary) 10%, transparent);
		flex-shrink: 0;
	}
	.request-service {
		font-size: 1rem;
		font-weight: 600;
		margin-top: 0.5rem;
	}
	.request-detail {
		margin-top: 0.375rem;
		font-size: 0.875rem;
		line-height: 1.5;
		color: var(--color-muted-foreground);
	}
	.scene-art {
		position: absolute;
		top: 28%;
		right: -5%;
		width: 67%;
		aspect-ratio: 3 / 2;
		pointer-events: none;
	}

	.scene-art img {
		display: block;
		width: 100%;
		height: 100%;
		object-fit: contain;
	}
	.key-placement {
		position: absolute;
		height: 160px;
		width: 116px;
		right: 3%;
		top: 0;
	}
	.calendar-placement {
		position: relative;
		width: 70%;
		left: 9%;
	}
	.main-story .question-stack {
		width: 75%;
		padding-top: 1rem;
		z-index: 1;
	}
	.conversation-story:not(.main-story) .call-surface,
	.conversation-story:not(.main-story) .request {
		width: calc(100% - 1.5rem);
	}

	.outbound-result {
		position: relative;
		margin-top: 1.25rem;
		left: 9%;
		width: 86%;
	}
	.outbound-prompt {
		font-size: 0.75rem;
		line-height: 1.5;
		margin-bottom: 0.5rem;
		padding: 0.375rem 0.5rem;
		width: fit-content;
		max-width: 100%;
		background: color-mix(in srgb, var(--color-primary) 7%, var(--color-background));
		border-radius: 0.75rem 0.75rem 0.75rem 0.25rem;
	}

	.key-art {
		display: block;
		height: 160px;
		width: 116px;
		transform: rotate(18deg);
	}
	.key-inlay {
		fill: color-mix(in srgb, var(--color-primary) 7%, var(--color-primary-foreground));
		stroke: var(--color-primary-foreground);
		stroke-width: 0.75;
	}
	.key-lock {
		stroke: var(--color-muted-foreground);
		stroke-width: 1.6;
		stroke-linejoin: round;
	}
	.small-call {
		position: relative;
		z-index: 2;
		display: flex;
		align-items: center;
		gap: 0.625rem;
		left: 7%;
		width: 75%;
		padding: 1rem;
		font-size: 0.75rem;
	}
	.soft-icon {
		display: grid;
		place-items: center;
		height: 2rem;
		width: 2rem;
		flex-shrink: 0;
		border-radius: 50%;
		color: var(--color-primary);
		background: color-mix(in srgb, var(--color-primary) 8%, transparent);
	}
	.ready-result {
		display: flex;
		gap: 0.625rem;
		align-items: center;
		padding: 1rem;
		font-size: 0.875rem;
		line-height: 1.5;
	}
	.question-stack {
		position: relative;
		margin: 0 3%;
	}
	.question-bubble {
		position: relative;
		z-index: 2;
		width: fit-content;
		max-width: 88%;
		margin-left: auto;
		padding: 0.75rem 1rem;
		background: color-mix(in srgb, var(--color-primary) 7%, var(--color-background));
		border-radius: 1.25rem 1.25rem 0.375rem 1.25rem;
		font-size: 0.875rem;
		line-height: 1.5;
	}
	.answer-bubble {
		position: relative;
		display: flex;
		gap: 0.75rem;
		align-items: center;
		margin-top: 0.75rem;
		padding: 1rem;
		font-size: 0.875rem;
		line-height: 1.5;
	}
	.answer-bubble .brand-mark {
		height: 2rem;
		width: 2rem;
		border-radius: 0.625rem;
	}
	.answer-source {
		display: flex;
		align-items: center;
		gap: 0.375rem;
		margin: 0.75rem 0 0 1rem;
		color: var(--color-muted-foreground);
		font-size: 0.6875rem;
	}
	.calendar {
		padding: 1rem;
	}
	.calendar-heading {
		display: flex;
		gap: 0.5rem;
		align-items: center;
		padding-bottom: 0.875rem;
		color: var(--color-muted-foreground);
		font-size: 0.75rem;
	}
	.calendar-grid {
		display: grid;
		grid-template-columns: repeat(7, 1fr);
		gap: 0.25rem;
		font-size: 0.75rem;
		color: var(--color-muted-foreground);
	}
	.calendar-grid > span {
		display: grid;
		place-items: center;
		position: relative;
		aspect-ratio: 1;
	}
	.chosen {
		color: var(--color-primary-foreground);
	}
	.day-highlight {
		position: absolute;
		inset: 0;
		border-radius: 50%;
		background: var(--color-primary);
	}
	.reminder-placement {
		position: relative;
		margin-top: -0.75rem;
		left: 23%;
		width: 69%;
	}
	.reminder-result {
		display: flex;
		align-items: center;
		gap: 0.625rem;
		padding: 0.875rem 1rem;
		font-size: 0.875rem;
	}
	@media (scripting: enabled) and (prefers-reduced-motion: no-preference) {
		.conversation-story:not(.static-illustration) [data-story-result] {
			opacity: 0;
		}
	}

	@container (max-width: 280px) {
		.small-call .voice-wave {
			display: none;
		}
	}
	@container (max-width: 320px) {
		.main-story .voice-wave {
			display: none;
		}
	}
	@container (max-width: 420px) {
		.illustration {
			--request-offset: 0.75rem;
		}
		.main-story .illustration {
			min-height: 280px;
		}
		.call-surface {
			width: 88%;
		}
		.scene-art {
			top: 38%;
			right: -8%;
			width: 62%;
		}
		.request {
			width: 82%;
		}
		.main-story .question-stack {
			width: 94%;
		}
		.main-story:has(.question-stack) .scene-art {
			top: 48%;
		}
		.reminder-placement {
			width: 79%;
			left: 18%;
		}
	}
</style>
