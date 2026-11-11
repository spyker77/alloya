import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount, type Component } from 'svelte';
import { goto } from '$app/navigation';
import { toast } from 'svelte-sonner';
import * as api from '#lib/api/generated/index.js';
import type { AssistantResponse, KnowledgeDocumentResponse, TeamResponse } from '#lib/api/generated/index.js';
import { TeamForm } from '#lib/components/team-form/index.js';
import { MarkdownEditor } from '#lib/components/ui/markdown-editor/index.js';
import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
import TeamEdit from '../../../src/routes/dashboard/teams/[id]/+page.svelte';
import TeamNew from '../../../src/routes/dashboard/teams/new/+page.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import * as shared from '#lib/i18n/messages-shared.js';
import { openSocket, closeSocket } from '#lib/utils/socket.js';

vi.mock('svelte-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('#lib/utils/socket.js', () => ({ openSocket: vi.fn(), closeSocket: vi.fn() }));
vi.mock('#lib/utils/metrika.js', () => ({ reachGoal: vi.fn(), MetrikaGoal: { TestCallStarted: 'test' } }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	updateTeam: vi.fn(),
	createTeam: vi.fn(),
	applyTeamTemplate: vi.fn(),
	cloneTeam: vi.fn(),
	deleteTeam: vi.fn(),
	queueTestCall: vi.fn()
}));

const DATE = '2026-09-09T00:00:00Z';
const documentFixture: KnowledgeDocumentResponse = {
	id: 'document',
	filename: 'prices.md',
	original_filename: 'Прайс.md',
	content_type: 'text/markdown',
	file_size: 100,
	status: api.KnowledgeDocumentStatusEnum.READY,
	error_message: null,
	created_at: DATE,
	updated_at: DATE
};

function assistant(id: string, name: string, documents: KnowledgeDocumentResponse[]): AssistantResponse {
	return {
		id,
		name,
		description: null,
		system_prompt: 'Уточните имя и цель обращения.',
		voice: api.YandexVoiceEnum.DENIS,
		amplua: api.YandexAmpluaEnum.NEUTRAL,
		first_message: null,
		first_message_mode: api.FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
		enabled_builtin_tools: [],
		recording_enabled: false,
		recording_consent_message: null,
		role_type: api.AgentRoleEnum.CUSTOM,
		transcript_email_recipients: [],
		forward_phone_number: null,
		avatar_url: null,
		team_id: 'team',
		knowledge_documents: documents,
		self_improve_enabled: false,
		enhanced_system_prompt: null,
		enabled_integration_connection_ids: [],
		enabled_mcp_connection_ids: [],
		created_at: DATE,
		updated_at: DATE
	};
}

const assistants = [
	assistant('entry', 'Анна', []),
	assistant('specialist', 'Борис', [documentFixture]),
	assistant('other', 'Вера', [])
];
const team: TeamResponse = {
	id: 'team',
	name: 'Команда',
	description: null,
	entry_assistant_id: 'entry',
	members: assistants.slice(0, 2),
	created_at: DATE,
	updated_at: DATE
};
const mounted: Record<string, unknown>[] = [];

function show<Props extends object>(component: Component<Props>, props: NoInfer<Props>) {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(component, { target, props, intro: false }));
	flushSync();
	return target;
}

function button(target: HTMLElement, label: string) {
	const found = [...target.querySelectorAll('button')].find(
		(item) => item.textContent?.trim() === label || item.getAttribute('aria-label') === label
	);
	expect(found, label).toBeDefined();
	return found!;
}

function selectMember(target: HTMLElement, name: string) {
	const found = [...target.querySelectorAll<HTMLButtonElement>('button[aria-pressed]')].find((item) =>
		item.textContent?.includes(name)
	);
	expect(found).toBeDefined();
	found!.click();
	flushSync();
}

async function selectEntry(target: HTMLElement, id: string) {
	target
		.querySelector<HTMLButtonElement>('#team-entry')!
		.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
	flushSync();
	await vi.waitFor(() => expect(document.querySelector('[role="option"]')).not.toBeNull());
	const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
		(item) => item.textContent?.trim() === assistants.find((assistant) => assistant.id === id)!.name
	)!;
	option.dispatchEvent(new MouseEvent('pointerup', { bubbles: true, cancelable: true }));
	flushSync();
}

function fill(target: HTMLElement, selector: string, value: string) {
	const input = target.querySelector<HTMLInputElement>(selector)!;
	input.value = value;
	input.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
}

beforeEach(() => {
	vi.stubGlobal(
		'AudioContext',
		class {
			state = 'running';
			destination = {};
			audioWorklet = { addModule: async () => {} };
			createGain() {
				return { connect() {} };
			}
			createMediaStreamSource() {
				return { connect() {} };
			}
			close() {}
		}
	);
	vi.stubGlobal(
		'AudioWorkletNode',
		class {
			port = { onmessage: null };
			connect() {}
		}
	);
	Object.defineProperty(navigator, 'mediaDevices', {
		configurable: true,
		value: { getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }) }
	});
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
	vi.mocked(openSocket).mockReturnValue({ readyState: WebSocket.CONNECTING } as WebSocket);
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

describe('setup shared controls', () => {
	it('keeps both editor modes named when their visible labels are hidden', () => {
		vi.stubGlobal(
			'IntersectionObserver',
			class {
				observe() {}
				disconnect() {}
			}
		);
		const target = show(MarkdownEditor, { value: 'Инструкция QA' });
		const radios = [...target.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
		expect(radios).toHaveLength(2);
		for (const [index, label] of [shared.common_edit(), shared.common_preview()].entries()) {
			const radio = radios[index];
			radio.querySelector('span')!.hidden = true;
			expect(radio.getAttribute('aria-label')).toBe(label);
			radio.click();
			flushSync();
			expect(radio.getAttribute('aria-checked')).toBe('true');
			expect(radios[1 - index].getAttribute('aria-checked')).toBe('false');
		}
		expect(target.querySelector('.markdown-preview')?.textContent?.trim()).toBe('Инструкция QA');
	});

	it('gives the dialog close a coarse-pointer target without confirming the action', async () => {
		const onConfirm = vi.fn();
		const title = 'Несохранённые изменения команды Сверхдлинноенеразрывноеназвание';
		show(ConfirmDialog, { open: true, title, onConfirm });
		await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).not.toBeNull());
		const dialog = document.querySelector<HTMLElement>('[role="dialog"]')!;
		expect(
			[...dialog.querySelectorAll('[data-action-layout="stack"] button')].map((action) => action.textContent?.trim())
		).toEqual([shared.common_confirm(), shared.common_cancel()]);
		const close = button(dialog, shared.common_close());
		for (const token of ['pointer-coarse:h-11', 'pointer-coarse:w-11', 'shrink-0', 'p-1.5']) {
			expect(close.classList.contains(token), token).toBe(true);
		}
		const heading = dialog.querySelector('[data-dialog-title]')!;
		expect(heading.textContent).toBe(title);
		expect(heading.classList.contains('break-words')).toBe(true);
		expect(close.querySelector('svg')?.classList.contains('h-4')).toBe(true);
		close.click();
		flushSync();
		await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).toBeNull());
		expect(onConfirm).not.toHaveBeenCalled();
	});
});

describe('selected members knowledge guidance', () => {
	it('keeps one profile link per assistant and shows file guidance only on selected members', () => {
		const target = show(TeamForm, {
			name: '',
			description: '',
			memberIds: ['entry', 'specialist'],
			entryAssistantId: 'entry',
			assistants
		});
		expect(target.querySelector('button[aria-pressed="true"]')?.textContent).toContain(m.teams_form_noknowledge());
		expect(target.textContent).toContain(m.teams_form_noknowledgehint());
		expect(
			[...target.querySelectorAll('a')].map((link) => [link.getAttribute('aria-label'), link.getAttribute('href')])
		).toEqual(
			assistants.map((assistant) => [
				m.teams_form_profile({ name: assistant.name }),
				`/dashboard/assistants/${assistant.id}`
			])
		);
		expect(target.querySelector('button a')).toBeNull();
		selectMember(target, 'Анна');
		expect(target.textContent).not.toContain(m.teams_form_noknowledge());
		selectMember(target, 'Вера');
		expect(
			[...target.querySelectorAll('button[aria-pressed="true"]')].find((item) => item.textContent?.includes('Вера'))
				?.textContent
		).toContain(m.teams_form_noknowledge());
	});

	it.each([{ available: [] }, { available: assistants }])(
		'does not warn when no member is selected',
		({ available }) => {
			const target = show(TeamForm, {
				name: '',
				description: '',
				memberIds: [],
				entryAssistantId: null,
				assistants: available
			});
			expect(target.textContent).not.toContain(m.teams_form_noknowledge());
		}
	);

	it.each(Object.values(api.KnowledgeDocumentStatusEnum))(
		'does not confuse selected %s files with no files or claim readiness',
		(status) => {
			const target = show(TeamForm, {
				name: '',
				description: '',
				memberIds: ['entry'],
				entryAssistantId: 'entry',
				assistants: [assistant('entry', 'Анна', [{ ...documentFixture, status }])]
			});
			expect(target.textContent).not.toContain(m.teams_form_noknowledge());
			expect(target.textContent).not.toMatch(/готов[а-яё]* к|не готов/iu);
		}
	);

	it('allows creating a prompt-only team and explains template setup before selection', async () => {
		vi.mocked(api.createTeam).mockResolvedValue(team);
		const target = show(TeamNew, { data: { assistants, templates: [] } });
		expect(target.textContent).toContain(m.teams_templates_description());
		fill(target, '#team-name', 'Приём обращений');
		selectMember(target, 'Анна');
		expect(target.textContent).toContain(m.teams_form_noknowledge());
		expect(button(target, m.teams_createteam()).disabled).toBe(false);
		button(target, m.teams_createteam()).click();
		await vi.waitFor(() =>
			expect(api.createTeam).toHaveBeenCalledWith(
				expect.objectContaining({
					body: expect.objectContaining({ member_ids: ['entry'], entry_assistant_id: 'entry' })
				})
			)
		);
		expect(api.queueTestCall).not.toHaveBeenCalled();
		expect(openSocket).not.toHaveBeenCalled();
	});
});

describe('saved team test boundary', () => {
	it('names and tests the saved entry even when it is not the first member and has no files', async () => {
		const target = show(TeamEdit, { data: { team: { ...team, members: [...team.members].reverse() }, assistants } });
		expect(
			[...target.querySelectorAll('[data-page-header] [data-action-layout="adaptive"] button')].map((action) =>
				action.textContent?.trim()
			)
		).toEqual([m.try_conversation(), shared.common_duplicate()]);
		expect(button(target, shared.common_duplicate()).textContent?.trim()).toBe(shared.common_duplicate());
		expect(target.querySelector('#team-entry')?.textContent).toContain('Анна');
		for (const member of team.members) {
			expect(target.querySelectorAll(`a[href="/dashboard/assistants/${member.id}"]`)).toHaveLength(1);
			expect(
				target.querySelector(`a[href="/dashboard/assistants/${member.id}"]`)?.getAttribute('aria-label')
			).toContain(member.name);
		}
		expect(button(target, m.try_conversation()).disabled).toBe(false);
		button(target, m.try_conversation()).click();
		flushSync();
		button(target, m.playground_webcall()).click();
		flushSync();
		await vi.waitFor(() =>
			expect(openSocket).toHaveBeenCalledWith(expect.stringContaining('assistant_id=entry'), null)
		);
	});

	it.each(['entry', 'membership'])('gates a changed %s and unmounts an already open test', async (change) => {
		const target = show(TeamEdit, { data: { team, assistants } });
		button(target, m.try_conversation()).click();
		flushSync();
		button(target, m.playground_webcall()).click();
		flushSync();
		await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(1));
		const socket = vi.mocked(openSocket).mock.results[0].value;
		vi.mocked(closeSocket).mockClear();
		if (change === 'entry') await selectEntry(target, 'specialist');
		else selectMember(target, 'Борис');
		expect(button(target, m.try_conversation()).disabled).toBe(true);
		expect(target.querySelector('#team-test-draft')?.textContent).toBe(m.teams_testsavefirst());
		expect(target.textContent).not.toContain(m.teams_testpanel_title());
		expect(closeSocket).toHaveBeenCalledWith(socket, expect.any(String));
		if (change === 'entry') await selectEntry(target, 'entry');
		else selectMember(target, 'Борис');
		expect(button(target, m.try_conversation()).disabled).toBe(false);
		expect(target.querySelector('#team-test-draft')).toBeNull();
		expect(target.textContent).not.toContain(m.teams_testpanel_title());
	});

	it('compares membership as a set and does not gate metadata-only drafts', () => {
		const target = show(TeamEdit, { data: { team: { ...team, members: assistants }, assistants } });
		selectMember(target, 'Борис');
		expect(button(target, m.try_conversation()).disabled).toBe(true);
		selectMember(target, 'Борис');
		fill(target, '#team-name', 'Другое название');
		fill(target, '#team-description', 'Другое описание');
		expect(button(target, m.try_conversation()).disabled).toBe(false);
		expect(target.querySelector('#team-test-draft')).toBeNull();
	});

	it('requires saving a new member in an empty saved team', () => {
		const target = show(TeamEdit, { data: { team: { ...team, members: [], entry_assistant_id: null }, assistants } });
		expect(target.textContent).not.toContain(m.try_conversation());
		expect(button(target, shared.common_duplicate()).disabled).toBe(false);
		selectMember(target, 'Анна');
		expect(button(target, m.try_conversation()).disabled).toBe(true);
		expect(target.querySelector('#team-test-draft')).not.toBeNull();
		expect(openSocket).not.toHaveBeenCalled();
	});

	it('normalizes the existing null-entry fallback without a false draft gate', () => {
		const target = show(TeamEdit, { data: { team: { ...team, entry_assistant_id: null }, assistants } });
		expect(button(target, m.try_conversation()).disabled).toBe(false);
		expect(target.querySelector('#team-entry')?.textContent).toContain('Анна');
	});

	it('keeps the draft blocked while saving and after a failed save', async () => {
		let fail!: (error: Error) => void;
		vi.mocked(api.updateTeam).mockReturnValue(
			new Promise((_, reject) => {
				fail = reject;
			})
		);
		const target = show(TeamEdit, { data: { team, assistants } });
		await selectEntry(target, 'specialist');
		button(target, shared.common_save()).click();
		flushSync();
		expect(button(target, shared.common_save()).disabled).toBe(true);
		expect(button(target, m.try_conversation()).disabled).toBe(true);
		fail(new Error('Не удалось сохранить команду'));
		await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith('Не удалось сохранить команду'));
		flushSync();
		expect(button(target, shared.common_save()).disabled).toBe(false);
		expect(button(target, m.try_conversation()).disabled).toBe(true);
		expect(goto).not.toHaveBeenCalled();
	});

	it('enables the newly saved entry on reopening, never by submitting the old target', async () => {
		vi.mocked(api.updateTeam).mockResolvedValue({ ...team, entry_assistant_id: 'specialist' });
		const target = show(TeamEdit, { data: { team, assistants } });
		await selectEntry(target, 'specialist');
		button(target, shared.common_save()).click();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/dashboard/teams'));
		expect(api.updateTeam).toHaveBeenCalledWith(
			expect.objectContaining({ body: expect.objectContaining({ entry_assistant_id: 'specialist' }) })
		);
		const reopened = show(TeamEdit, { data: { team: { ...team, entry_assistant_id: 'specialist' }, assistants } });
		expect(button(reopened, m.try_conversation()).disabled).toBe(false);
		expect(reopened.querySelector('#team-entry')?.textContent).toContain('Борис');
		button(reopened, m.try_conversation()).click();
		flushSync();
		button(reopened, m.playground_webcall()).click();
		flushSync();
		await vi.waitFor(() =>
			expect(openSocket).toHaveBeenCalledWith(expect.stringContaining('assistant_id=specialist'), null)
		);
	});
});
