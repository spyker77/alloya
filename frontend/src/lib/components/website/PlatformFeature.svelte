<script lang="ts">
	import { cn } from '$lib/utils';
	import type { IconComponent } from '$lib/types';
	import { CheckCircle2 } from 'lucide-svelte';

	interface Props {
		icon: IconComponent;
		label: string;
		title: string;
		description: string;
		features: string[];
		reverse?: boolean;
		/**
		 * Optional screenshot URL. When provided, replaces the gradient icon
		 * box. The capture pipeline produces matched ``-dark.webp`` /
		 * ``-light.webp`` pairs (see ``frontend/scripts/marketing-screenshots``);
		 * pass the base path WITHOUT a theme suffix or extension and the
		 * component will render both variants and let CSS hide the inactive
		 * one based on the ``<html class="dark">`` selector. This avoids a
		 * SSR / hydration flash that happens with JS-driven image swapping
		 * (the server has no ``localStorage`` and would always pick light).
		 *
		 * Example: ``image="/images/platform/assistants"`` produces
		 * ``assistants-dark.webp`` and ``assistants-light.webp``.
		 */
		image?: string;
		imageAlt?: string;
		class?: string;
	}

	let {
		icon: Icon,
		label,
		title,
		description,
		features,
		reverse = false,
		image,
		imageAlt = '',
		class: className
	}: Props = $props();
</script>

<div class={cn('grid grid-cols-1 items-start gap-8 lg:grid-cols-2 lg:gap-16', className)}>
	<!-- Text side — sticky on desktop (text is shorter than screenshots) -->
	<div class="lg:sticky lg:top-28 lg:py-8">
		<div
			class="text-primary border-primary/20 bg-primary/5 mb-3 inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium"
		>
			<Icon class="h-3.5 w-3.5" aria-hidden="true" />
			{label}
		</div>
		<h2 class="text-foreground mb-3 text-2xl font-bold tracking-tight sm:text-3xl">{title}</h2>
		<p class="text-muted-foreground mb-6 text-base leading-relaxed sm:text-lg">{description}</p>
		<ul class="space-y-3">
			{#each features as feature (feature)}
				<li class="flex items-start gap-3">
					<CheckCircle2 class="text-success mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
					<span class="text-foreground text-sm">{feature}</span>
				</li>
			{/each}
		</ul>
	</div>

	<!-- Visual side -->
	<div class={cn('flex justify-center', reverse && 'lg:order-first')}>
		{#if image}
			<!-- Dashboard screenshot — rendered as a pair of images, one
			     hidden per theme. The dark variant is always present in
			     the DOM (no flash on first paint when loading in dark
			     mode); the light variant is loaded by the browser only
			     when the dark class is removed (Tailwind's ``dark:hidden``
			     keeps it ``display: none`` for dark-mode users so the
			     bytes still come down with ``loading="lazy"`` but never
			     paint). -->
			<div class="glass-subtle shadow-soft relative w-full overflow-hidden rounded-2xl sm:rounded-3xl">
				<div class="bg-primary/15 absolute -inset-[1px] -z-10 rounded-2xl sm:rounded-3xl" aria-hidden="true"></div>
				<img
					src="{image}-dark.webp"
					alt={imageAlt}
					width="640"
					height="400"
					class="hidden h-auto w-full rounded-2xl sm:rounded-3xl dark:block"
					loading="lazy"
				/>
				<img
					src="{image}-light.webp"
					alt={imageAlt}
					width="640"
					height="400"
					class="block h-auto w-full rounded-2xl sm:rounded-3xl dark:hidden"
					loading="lazy"
				/>
			</div>
		{:else}
			<!-- Abstract gradient representation -->
			<div class="glass-subtle relative flex aspect-square w-full max-w-sm items-center justify-center rounded-3xl">
				<div class="bg-primary/10 absolute inset-0 rounded-3xl"></div>
				<div class="relative flex flex-col items-center gap-4">
					<div class="bg-primary shadow-soft flex h-20 w-20 items-center justify-center rounded-2xl">
						<Icon class="h-10 w-10 text-white" aria-hidden="true" />
					</div>
					<span class="text-muted-foreground text-sm font-medium">{label}</span>
				</div>
			</div>
		{/if}
	</div>
</div>
