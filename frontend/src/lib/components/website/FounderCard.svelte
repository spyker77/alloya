<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { cn } from '$lib/utils';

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

<div class={cn('glass-subtle card-interactive group relative overflow-hidden rounded-2xl', className)}>
	<!-- Photo -->
	<div class="relative aspect-square overflow-hidden">
		{#if photo}
			<img src={photo} alt={name} width="400" height="400" class="h-full w-full object-cover" loading="lazy" />
		{:else}
			<div class="bg-primary flex h-full w-full items-center justify-center text-5xl font-bold text-white">
				{initials}
			</div>
		{/if}
	</div>

	<!-- Text content -->
	<div class="relative p-5 sm:p-6">
		<div class="mb-3 flex items-start justify-between">
			<div>
				<h3 class="text-foreground text-lg font-semibold">{name}</h3>
				<p class="text-primary text-sm font-medium">{role}</p>
			</div>
			{#if telegram}
				<a
					href={telegram}
					target="_blank"
					rel="noopener noreferrer"
					class="text-muted-foreground hover:text-primary shrink-0 transition-colors"
					aria-label={m.website_foundertelegram({ name })}
				>
					<svg class="h-5 w-5" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"
						><path
							d="M11.944 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0a12 12 0 0 0-.056 0zm4.962 7.224c.1-.002.321.023.465.14a.506.506 0 0 1 .171.325c.016.093.036.306.02.472-.18 1.898-.962 6.502-1.36 8.627-.168.9-.499 1.201-.82 1.23-.696.065-1.225-.46-1.9-.902-1.056-.693-1.653-1.124-2.678-1.8-1.185-.78-.417-1.21.258-1.91.177-.184 3.247-2.977 3.307-3.23.007-.032.014-.15-.056-.212s-.174-.041-.249-.024c-.106.024-1.793 1.14-5.061 3.345-.48.33-.913.49-1.302.48-.428-.008-1.252-.241-1.865-.44-.752-.245-1.349-.374-1.297-.789.027-.216.325-.437.893-.663 3.498-1.524 5.83-2.529 6.998-3.014 3.332-1.386 4.025-1.627 4.476-1.635z"
						/></svg
					>
				</a>
			{/if}
		</div>
		<p class="text-muted-foreground text-sm leading-relaxed">{bio}</p>
	</div>
</div>
