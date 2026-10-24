<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { cn } from '#lib/utils/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import TelegramIcon from '#lib/components/icons/TelegramIcon.svelte';

	interface Props {
		name: string;
		role: string;
		bio: string;
		initials: string;
		photo?: string;
		telegram?: string;
		class?: string;
	}

	let { name, role, bio, initials, photo, telegram, class: className }: Props = $props();
</script>

<div
	class={cn(
		'surface-frosted border-surface-border card-interactive group relative overflow-hidden rounded-2xl border',
		className
	)}
>
	<div class="relative aspect-square overflow-hidden">
		{#if photo}
			<img src={photo} alt={name} width="400" height="400" class="h-full w-full object-cover" loading="lazy" />
		{:else}
			<div class="bg-primary flex h-full w-full items-center justify-center text-5xl font-bold text-white">
				{initials}
			</div>
		{/if}
	</div>

	<div class="relative p-5 sm:p-6">
		<div class="mb-3 flex items-start justify-between">
			<div>
				<h2 class="text-foreground text-lg font-semibold">{name}</h2>
				<p class="text-muted-foreground text-sm font-medium">{role}</p>
			</div>
			{#if telegram}
				<Button
					href={telegram}
					target="_blank"
					rel="noopener noreferrer"
					variant="ghost"
					size="icon"
					class="text-muted-foreground shrink-0"
					aria-label={m.website_foundertelegram({ name })}
				>
					<TelegramIcon />
				</Button>
			{/if}
		</div>
		<p class="text-muted-foreground text-sm leading-relaxed">{bio}</p>
	</div>
</div>
