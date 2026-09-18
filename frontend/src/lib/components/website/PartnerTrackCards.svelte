<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { cn } from '$lib/utils';
	import { CircleCheck } from '@lucide/svelte';
	import { PARTNER_TIERS } from '$lib/data/partner-tiers';

	const TIER_COPY = {
		consultant: {
			name: m.website_partners_track_consultant_name,
			requirement: m.website_partners_track_consultant_requirement,
			perks: [
				m.website_partners_track_consultant_perk1,
				m.website_partners_track_consultant_perk2,
				m.website_partners_track_consultant_perk3
			]
		},
		integrator: {
			name: m.website_partners_track_integrator_name,
			requirement: m.website_partners_track_integrator_requirement,
			perks: [
				m.website_partners_track_integrator_perk1,
				m.website_partners_track_integrator_perk2,
				m.website_partners_track_integrator_perk3
			]
		},
		strategist: {
			name: m.website_partners_track_strategist_name,
			requirement: m.website_partners_track_strategist_requirement,
			perks: [
				m.website_partners_track_strategist_perk1,
				m.website_partners_track_strategist_perk2,
				m.website_partners_track_strategist_perk3
			]
		}
	} as const;
</script>

<div class="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-3">
	{#each PARTNER_TIERS as tier (tier.key)}
		{@const copy = TIER_COPY[tier.key]}
		<div
			class={cn(
				'surface shadow-soft-lg duration-slow relative flex flex-col rounded-2xl p-6 text-left transition-[box-shadow,border-color,opacity] sm:p-8',
				tier.featured ? 'glow-border' : 'border-surface-border border'
			)}
		>
			<h3 class="text-foreground text-lg font-bold">{copy.name()}</h3>
			<p class="text-muted-foreground mt-1 text-sm">
				{copy.requirement()}
			</p>

			<div class="mt-6 flex items-baseline gap-2">
				<span class="text-foreground text-4xl font-extrabold tracking-tight tabular-nums">
					{Math.round(tier.share * 100)}%
				</span>
				<span class="text-muted-foreground text-sm font-medium">{m.website_partners_track_share_lifetime()}</span>
			</div>

			<div class="border-border mt-6 border-t pt-5">
				<ul class="space-y-3 text-sm">
					{#each copy.perks as perk, i (i)}
						<li class="flex items-start gap-2">
							<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
							<span class="text-muted-foreground">{perk()}</span>
						</li>
					{/each}
				</ul>
			</div>
		</div>
	{/each}
</div>
