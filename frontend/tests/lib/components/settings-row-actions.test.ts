import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount, type Component } from 'svelte';
import { toast } from 'svelte-sonner';
import * as api from '#lib/api/generated/index.js';
import type { ApiKeyResponse, InviteResponse } from '#lib/api/generated/index.js';
import TeamTab from '#lib/components/settings/TeamTab.svelte';
import ApiKeysTab from '#lib/components/settings/ApiKeysTab.svelte';
import { copyText } from '#lib/utils/browser.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import * as shared from '#lib/i18n/messages-shared.js';

vi.mock('svelte-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('#lib/utils/browser.js', async (original) => ({
	...(await original<typeof import('#lib/utils/browser.js')>()),
	copyText: vi.fn()
}));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	listWorkspaceMembers: vi.fn(),
	listInvites: vi.fn(),
	deleteInvite: vi.fn(),
	listApiKeys: vi.fn(),
	rotateApiKey: vi.fn(),
	deactivateApiKey: vi.fn()
}));

const DATE = '2026-09-14T00:00:00Z';
const invite: InviteResponse = {
	id: 'invite',
	code: 'test-invite',
	role: 'member',
	expires_at: null,
	max_uses: null,
	uses: 0,
	created_at: DATE
};
const key: ApiKeyResponse = {
	id: 'key',
	name: 'Ключ интеграции',
	key_prefix: 'test',
	role: 'member',
	is_active: true,
	expires_at: null,
	last_used_at: null,
	rotated_at: DATE,
	created_at: DATE
};
const mounted: Record<string, unknown>[] = [];

function show<Props extends object>(component: Component<Props>, props: NoInfer<Props>) {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(component, { target, props, intro: false }));
	flushSync();
	return target;
}

function action(target: ParentNode, label: string) {
	const button = [...target.querySelectorAll<HTMLButtonElement>('button')].find(
		(item) => item.getAttribute('aria-label') === label
	);
	expect(button, label).toBeDefined();
	return button!;
}

beforeEach(() => {
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
	vi.mocked(api.listWorkspaceMembers).mockResolvedValue([]);
	vi.mocked(api.listInvites).mockResolvedValue([invite]);
	vi.mocked(api.listApiKeys).mockResolvedValue({ items: [key], total: 1, page: 1, page_size: 100 });
	vi.mocked(copyText).mockResolvedValue(true);
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

describe('settings row actions', () => {
	it('keeps invitation copy feedback on the same focused icon and reports failed copies', async () => {
		const target = show(TeamTab, { currentUser: null, isOwner: true, isAdmin: true });
		target.querySelector<HTMLButtonElement>('[role="radio"][aria-label="' + m.settings_invites() + '"]')!.click();
		await vi.waitFor(() => expect(target.querySelector('tbody tr')?.textContent).toContain(invite.code));
		const copy = action(target, shared.common_copylink());
		const remove = action(target, shared.common_delete());
		expect(copy.textContent?.trim()).toBe('');
		expect(remove.textContent?.trim()).toBe('');
		expect([...remove.classList]).not.toContain('bg-destructive');
		copy.focus();
		copy.click();
		await vi.waitFor(() => expect(copy.getAttribute('aria-label')).toBe(shared.common_copied()));
		expect(copyText).toHaveBeenCalledWith(window.location.origin + '/join?invite=' + invite.code);
		expect(document.activeElement).toBe(copy);
		expect(copy.querySelector('svg.lucide-check')).not.toBeNull();
		copy.click();
		await vi.waitFor(() => expect(copyText).toHaveBeenCalledTimes(2));
		expect(document.activeElement).toBe(copy);
		vi.mocked(copyText).mockResolvedValue(false);
		copy.click();
		await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith(shared.errors_copy_failed()));
		expect(toast.success).not.toHaveBeenCalled();
	});

	it('keeps a failed invite deletion retryable and removes only the successful row', async () => {
		let fail!: (error: Error) => void;
		vi.mocked(api.deleteInvite).mockImplementationOnce(
			() =>
				new Promise((_, reject) => {
					fail = reject;
				})
		);
		const target = show(TeamTab, { currentUser: null, isOwner: true, isAdmin: true });
		target.querySelector<HTMLButtonElement>('[role="radio"][aria-label="' + m.settings_invites() + '"]')!.click();
		await vi.waitFor(() => expect(target.querySelector('tbody tr')?.textContent).toContain(invite.code));
		const remove = action(target, shared.common_delete());
		remove.click();
		flushSync();
		expect(remove.disabled).toBe(true);
		expect(remove.querySelector('[role="status"]')).not.toBeNull();
		fail(new Error('offline'));
		await vi.waitFor(() => expect(remove.disabled).toBe(false));
		expect(target.querySelector('tbody tr')?.textContent).toContain(invite.code);
		vi.mocked(api.deleteInvite).mockResolvedValue(undefined);
		remove.click();
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_noinvites()));
		expect(api.deleteInvite).toHaveBeenLastCalledWith({ path: { invite_id: invite.id }, throwOnError: true });
	});

	it('keeps invitation management unavailable to non-admins', () => {
		const target = show(TeamTab, { currentUser: null, isOwner: false, isAdmin: false });
		expect(target.querySelector('[role="radio"][aria-label="' + m.settings_invites() + '"]')).toBeNull();
		expect(api.listInvites).not.toHaveBeenCalled();
	});

	it('keeps API key actions icon-only and requires confirmation before changing credentials', async () => {
		const target = show(ApiKeysTab, {});
		await vi.waitFor(() => expect(target.querySelector('tbody tr')?.textContent).toContain(key.name));
		for (const label of [m.settings_rotate(), shared.common_delete()]) {
			const button = action(target, label);
			expect(button.textContent?.trim()).toBe('');
			button.click();
			await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).not.toBeNull());
			const cancel = [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')].find(
				(item) => item.textContent?.trim() === shared.common_cancel()
			)!;
			cancel.click();
			await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).toBeNull());
		}
		expect(api.rotateApiKey).not.toHaveBeenCalled();
		expect(api.deactivateApiKey).not.toHaveBeenCalled();
	});
});
