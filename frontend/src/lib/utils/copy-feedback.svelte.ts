import { toast } from 'svelte-sonner';

import { COPY_FEEDBACK_DURATION_MS } from '#lib/constants.js';
import * as m from '#lib/i18n/messages-shared.js';
import { copyText } from '#lib/utils/browser.js';

export interface CopyFeedback {
	readonly copiedKey: string | null;
	isCopied(key: string): boolean;
	copy(text: string, key?: string): Promise<boolean>;
	reset(): void;
}

export function createCopyFeedback(): CopyFeedback {
	let copiedKey = $state<string | null>(null);
	let timer: ReturnType<typeof setTimeout>;

	$effect(() => () => clearTimeout(timer));

	return {
		get copiedKey() {
			return copiedKey;
		},
		isCopied(key: string) {
			return copiedKey === key;
		},
		reset() {
			clearTimeout(timer);
			copiedKey = null;
		},
		async copy(text: string, key?: string) {
			if (!(await copyText(text))) {
				toast.error(m.errors_copy_failed());
				return false;
			}
			copiedKey = key ?? text;
			clearTimeout(timer);
			timer = setTimeout(() => (copiedKey = null), COPY_FEEDBACK_DURATION_MS);
			return true;
		}
	};
}
