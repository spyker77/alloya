<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';

	interface Props {
		message?: string;
		clearLabel?: string;
		onClear: () => void;
	}

	let { message, clearLabel, onClear }: Props = $props();
</script>

<Card>
	<CardContent class="p-6">
		<div class="py-8 text-center">
			<p class="text-muted-foreground">{message ?? m.common_noresults()}</p>
			<Button variant="link" onclick={onClear}>{clearLabel ?? m.common_clearfilters()}</Button>
		</div>
	</CardContent>
</Card>
