import { afterEach, expect, it, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import { goto } from '$app/navigation';
import AccountTab from '#lib/components/settings/AccountTab.svelte';

const api = vi.hoisted(() => ({ updateMyProfile: vi.fn(), getMyConsents: vi.fn() }));
const logout = vi.hoisted(() => vi.fn());
vi.mock('#lib/api/generated/index.js', async (original) => ({ ...(await original<object>()), ...api }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: { logout, setUser: vi.fn() } }));

let component: ReturnType<typeof mount> | undefined;

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
});

it.each([true, false])('returns to sign-in only after a successful password change: %s', async (succeeds) => {
	api.getMyConsents.mockResolvedValue({ marketing_email: false });
	let finish!: () => void;
	let fail!: (error: Error) => void;
	api.updateMyProfile.mockImplementation(
		() =>
			new Promise<void>((resolve, reject) => {
				finish = resolve;
				fail = reject;
			})
	);
	component = mount(AccountTab, {
		target: document.body,
		props: {
			currentUser: { id: 'owner', email: 'owner@example.com', workspace_role: 'owner' },
			isAdmin: false,
			workspace: null,
			workspaceName: ''
		}
	});
	await tick();
	for (const input of document.querySelectorAll<HTMLInputElement>('input[type="password"]')) {
		input.value = 'Replacement-password9!';
		input.dispatchEvent(new Event('input', { bubbles: true }));
	}
	await tick();
	const button = [...document.querySelectorAll('button')].find(
		(node) => node.textContent?.trim() === 'Обновить пароль'
	)!;
	button.click();
	await tick();
	expect(api.updateMyProfile).toHaveBeenCalledExactlyOnceWith({
		body: { password: 'Replacement-password9!' },
		throwOnError: true
	});
	expect(logout).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
	if (succeeds) finish();
	else fail(new Error('Password update failed'));
	await tick();
	await tick();
	if (succeeds) {
		expect(logout).toHaveBeenCalledTimes(1);
		expect(goto).toHaveBeenCalledWith('/login');
	} else {
		expect(logout).not.toHaveBeenCalled();
		expect(goto).not.toHaveBeenCalled();
		expect(document.querySelector<HTMLInputElement>('input[type="password"]')?.value).toBe('Replacement-password9!');
	}
});
