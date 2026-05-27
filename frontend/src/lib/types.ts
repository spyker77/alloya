// eslint-disable-next-line @typescript-eslint/consistent-type-imports -- value import required for typeof
import { Circle as _LucideRef } from 'lucide-svelte';
import type { Component } from 'svelte';
import type { IconProps } from 'lucide-svelte';

// Lucide class shape and Svelte 5 functional Components aren't structurally assignable, hence the union.
export type IconComponent = typeof _LucideRef | Component<IconProps>;
