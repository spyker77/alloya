<script lang="ts">
	import { navigating } from '$app/state';
	import * as m from '#lib/i18n/messages-shared.js';
</script>

{#if navigating.to}
	<div class="fixed inset-x-0 top-0 z-[100] h-0.5" role="progressbar" aria-label={m.aria_navigating()}>
		<div class="bg-primary h-full animate-[nav-progress_2s_ease-in-out_infinite]"></div>
	</div>
{/if}
