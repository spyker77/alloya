<script lang="ts">
	interface Props {
		class?: string;
	}
	let { class: className = '' }: Props = $props();
</script>

<!--
  alloya brand mark — a slender aloe vera leaf, gently curved,
  with the pointed tip at the upper-left and the base at the
  lower-right. Proportioned like a real aloe leaf: elongated
  sword-shape, widest in the middle, tapering to a fine point.
  Tiny marginal teeth and a center vein keep it unmistakably aloe.
-->
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="currentColor" class={className} aria-hidden="true">
	<!-- Slender aloe leaf with gentle curve -->
	<path
		d="
			M 4 1
			C 7 2.5, 11.5 6, 14.5 10.5
			C 17 14.5, 18.5 18.5, 18 22.5
			C 17.5 23.5, 16 23.5, 15.5 22.5
			C 14 19, 11 14.5, 9 10.5
			C 7 7, 4.5 3, 4 1
			Z
		"
	/>

	<!-- Tiny marginal teeth on outer (convex) edge -->
	<polygon points="12,7 12.8,6.3 12.5,8.2" />
	<polygon points="15.5,13 16.3,12.3 16,14.2" />
	<polygon points="17.5,18 18.3,17.3 18,19.2" />

	<!-- Tiny marginal teeth on inner (concave) edge -->
	<polygon points="7.5,6 6.7,5.3 7,7.2" />
	<polygon points="10,11.5 9.2,10.8 9.5,12.7" />
	<polygon points="14.5,19 13.7,18.3 14,20.2" />

	<!-- Center vein -->
	<path
		d="M 5 2 C 9 6, 12.5 11, 15 16 Q 16.5 19.5, 17 22"
		fill="none"
		stroke="white"
		stroke-opacity="0.25"
		stroke-width="0.6"
		stroke-linecap="round"
	/>
</svg>
