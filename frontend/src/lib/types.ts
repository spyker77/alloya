// eslint-disable-next-line @typescript-eslint/consistent-type-imports -- value import required for typeof
import { Circle as _LucideRef } from '@lucide/svelte';
import type { Component } from 'svelte';
import type { IconProps } from '@lucide/svelte';

export type IconComponent = typeof _LucideRef | Component<IconProps>;
