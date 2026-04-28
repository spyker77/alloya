// eslint-disable-next-line @typescript-eslint/consistent-type-imports -- value import required for typeof
import { Circle as _IconRef } from 'lucide-svelte';

/**
 * Shared type for lucide-svelte icon components.
 *
 * lucide-svelte (v0.562) still exports class-based Svelte 4 components
 * (SvelteComponentTyped), so we derive the type from an actual icon export.
 * When lucide-svelte migrates to Svelte 5's Component type, this can be
 * simplified to: `Component<{ class?: string; size?: number | string }>`.
 */
export type IconComponent = typeof _IconRef;
