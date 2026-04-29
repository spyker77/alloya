// eslint-disable-next-line @typescript-eslint/consistent-type-imports -- value import required for typeof
import { Circle as _LucideRef } from 'lucide-svelte';
import type { Component } from 'svelte';
import type { IconProps } from 'lucide-svelte';

/**
 * Any component that renders an icon — either a Lucide icon (legacy
 * `SvelteComponentTyped` class shape exported by lucide-svelte 1.x) or a
 * Svelte 5 functional `Component<IconProps>` (e.g. our `ThemeIcon` wrapper).
 *
 * The two are not structurally assignable, so the type must be a union.
 */
export type IconComponent = typeof _LucideRef | Component<IconProps>;
