import { countUp } from '#lib/utils/count-up.svelte.js';

export interface CountUpHarness {
	readonly value: number;
	set(next: number): void;
	destroy(): void;
}

export function mountCountUp(initial: number): CountUpHarness {
	let source = $state(initial);
	let counter: { readonly value: number } | undefined;
	const dispose = $effect.root(() => {
		counter = countUp(() => source);
	});
	return {
		get value() {
			return counter!.value;
		},
		set(next: number) {
			source = next;
		},
		destroy: dispose
	};
}
