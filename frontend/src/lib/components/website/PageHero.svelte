<script lang="ts">
	interface Props {
		title: string;
		subtitle: string;
	}

	let { title, subtitle }: Props = $props();
</script>

<section class="pb-16 sm:pb-20">
	<div class="website-container pt-16 sm:pt-32 lg:pt-40">
		<div class="mx-auto max-w-3xl text-center">
			<h1 class="text-foreground text-3xl font-extrabold tracking-tight sm:text-4xl lg:text-5xl">
				{title}
			</h1>
			<p class="text-muted-foreground mx-auto mt-6 max-w-2xl text-lg sm:text-xl">
				{subtitle}
			</p>
		</div>
	</div>
</section>
