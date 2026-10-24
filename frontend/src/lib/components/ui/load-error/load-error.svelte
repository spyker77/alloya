<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { TriangleAlert } from '@lucide/svelte';
	import type { IconComponent } from '#lib/types.js';

	interface Props {
		onRetry: () => void;
		message?: string;
		retrying?: boolean;
		icon?: IconComponent;
	}

	let { onRetry, message, retrying = false, icon: Icon = TriangleAlert }: Props = $props();
</script>

<div class="text-muted-foreground py-12 text-center">
	<Icon class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
	<p>{message ?? m.errors_loadingdata()}</p>
	<Button variant="outline" size="sm" class="mt-4" onclick={onRetry} disabled={retrying}>
		{m.common_retry()}
	</Button>
</div>
