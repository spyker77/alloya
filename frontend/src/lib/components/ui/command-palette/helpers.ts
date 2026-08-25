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

export function isToggleShortcut(e: KeyboardEvent): boolean {
	return e.key === 'k' && (e.metaKey || e.ctrlKey);
}

export function openCommandPalette(): void {
	document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true, bubbles: true }));
}
