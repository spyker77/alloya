import { SvelteSet } from 'svelte/reactivity';

// Assistant IDs optimistically hidden from lists after a delete, until a fetch confirms removal.
export const removedAssistantIds = new SvelteSet<string>();
