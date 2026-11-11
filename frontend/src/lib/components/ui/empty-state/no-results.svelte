<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';

	interface Props {
		message?: string;
	}

	let { message }: Props = $props();
</script>

<Card>
	<CardContent class="p-6">
		<div class="py-8 text-center">
			<p class="text-muted-foreground wrap-anywhere">{message ?? m.common_noresults()}</p>
		</div>
	</CardContent>
</Card>
