<script lang="ts">
	interface Section {
		id?: string;
		title: () => string;
		content: () => string;
	}

	interface Props {
		title: string;
		intro: string;
		sections: readonly Section[];
		lastUpdated: string;
	}

	let { title, intro, sections, lastUpdated }: Props = $props();
</script>

<section class="pt-16 pb-16 sm:pt-32 sm:pb-20 lg:pt-40 lg:pb-24">
	<div class="website-container max-w-3xl">
		<h1 class="text-foreground mb-6 text-3xl font-extrabold tracking-tight hyphens-auto sm:text-4xl lg:text-5xl">
			{title}
		</h1>

		<p class="text-muted-foreground mb-10 text-base leading-relaxed sm:text-lg">
			{intro}
		</p>

		<div class="space-y-10">
			{#each sections as section, i (i)}
				<div id={section.id} class="scroll-mt-24">
					<h2 class="text-foreground mb-3 text-xl font-semibold">
						{i + 1}. {section.title()}
					</h2>
					{#each section.content().split('\n\n') as paragraph, pi (pi)}
						<p class="text-muted-foreground text-sm leading-relaxed sm:text-base [&+p]:mt-3">
							{paragraph}
						</p>
					{/each}
				</div>
			{/each}
		</div>

		<div class="border-border mt-12 border-t pt-6">
			<p class="text-muted-foreground text-xs">{lastUpdated}</p>
		</div>
	</div>
</section>
