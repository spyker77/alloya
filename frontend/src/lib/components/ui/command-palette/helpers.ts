import type { IconComponent } from '$lib/types';

export type CommandItem = {
	id: string;
	label: string | (() => string);
	group: 'navigation' | 'assistants' | 'actions' | 'recent_calls';
	keywords: string[];
	icon?: IconComponent;
	href?: string;
	action?: () => void;
	subtitle?: string;
};

export function resolveLabel(item: CommandItem): string {
	return typeof item.label === 'function' ? item.label() : item.label;
}

/**
 * Determine whether a keyboard event should toggle the command palette open/closed.
 */
export function isToggleShortcut(e: KeyboardEvent): boolean {
	return e.key === 'k' && (e.metaKey || e.ctrlKey);
}

/**
 * Determine whether a keyboard event should close the palette.
 */
export function isCloseShortcut(e: KeyboardEvent, isOpen: boolean): boolean {
	return e.key === 'Escape' && isOpen;
}
