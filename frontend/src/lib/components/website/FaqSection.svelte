<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { FAQ_KEYS_ORDERED, faqEntryMessages } from '$lib/i18n/lookups-website';
	import { cn } from '$lib/utils';
	import { Accordion } from 'bits-ui';
	import { ChevronDown } from 'lucide-svelte';
	import SectionHeading from './SectionHeading.svelte';

	interface FaqEntry {
		q: () => string;
		a: () => string;
	}

	interface Props {
		heading?: string;
		subheading?: string;
		items?: readonly FaqEntry[];
		idPrefix?: string;
		class?: string;
	}

	let {
		heading = m.website_pricing_faq_title(),
		subheading = m.website_pricing_faq_subtitle(),
		items,
		idPrefix = 'faq',
		class: className
	}: Props = $props();

	const defaultItems: readonly FaqEntry[] = FAQ_KEYS_ORDERED.map((key) => {
		const e = faqEntryMessages(key);
		return { q: () => e?.q() ?? '', a: () => e?.a() ?? '' };
	});

	const resolvedItems = $derived(items ?? defaultItems);
</script>

<section class={cn('py-20 sm:py-28 lg:py-32', className)}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{heading}{/snippet}
			{#snippet subtitle()}{subheading}{/snippet}
		</SectionHeading>

		<div class="mx-auto max-w-2xl">
			<Accordion.Root type="multiple">
				{#each resolvedItems as entry, i (i)}
					<Accordion.Item value={`${idPrefix}-${i}`} class="border-border border-b">
						<Accordion.Header>
							<Accordion.Trigger
								class="text-foreground group flex w-full cursor-pointer items-center justify-between gap-4 py-5 text-left text-base font-medium transition-colors hover:text-[var(--color-primary)]"
							>
								{entry.q()}
								<ChevronDown
									class="text-muted-foreground h-5 w-5 shrink-0 transition-transform duration-300 group-data-[state=open]:rotate-180"
									aria-hidden="true"
								/>
							</Accordion.Trigger>
						</Accordion.Header>
						<Accordion.Content
							class="text-muted-foreground [animation:var(--animate-faq-slide-down)] overflow-hidden text-sm leading-relaxed data-[state=closed]:[animation:var(--animate-faq-slide-up)]"
						>
							<div class="pb-5">
								{entry.a()}
							</div>
						</Accordion.Content>
					</Accordion.Item>
				{/each}
			</Accordion.Root>
		</div>
	</div>
</section>
