<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { cn } from '#lib/utils/index.js';
	import { type StatusKind, VARIANT_ICONS, statusLabel, statusVariant } from './registry';

	interface Props {
		kind: StatusKind;
		status: string;
		class?: string;
	}

	let { kind, status, class: className }: Props = $props();

	const variant = $derived(statusVariant(kind, status));
	const Icon = $derived(VARIANT_ICONS[variant]);
</script>

<Badge {variant} class={cn('inline-flex items-center gap-1.5', className)}>
	<Icon class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
	{statusLabel(kind, status)}
</Badge>
