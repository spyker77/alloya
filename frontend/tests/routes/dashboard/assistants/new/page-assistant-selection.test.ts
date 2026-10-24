import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { goto } from '$app/navigation';
import * as api from '#lib/api/generated/index.js';
import { dashboardRoleMessages, voiceLabel, ampluaLabel } from '#lib/i18n/lookups-dashboard.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import AssistantNew from '../../../../../src/routes/dashboard/assistants/new/+page.svelte';
import type { WebMCP } from 'webmcp-types';
import { unsavedChanges } from '#lib/stores/unsaved-changes.svelte.js';
import { RESOURCE_TIMEOUT_MS } from '#lib/utils/resource.svelte.js';
import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';
import { toast } from 'svelte-sonner';

const access = vi.hoisted(() => ({ role: 'owner', hasWorkspace: true }));
vi.mock('#lib/stores/auth.svelte.js', () => ({
	auth: {
		get activeRole() {
			return access.role;
		},
		state: {
			get hasWorkspace() {
				return access.hasWorkspace;
			}
		}
	}
}));

vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	listDocuments: vi.fn().mockResolvedValue({ items: [] }),
	listConnections: vi.fn().mockResolvedValue({ items: [] }),
	listProviders: vi.fn().mockResolvedValue({ items: [] }),
	listVoices: vi.fn().mockResolvedValue(['sofia', 'vera', 'denis']),
	listMcpConnections: vi.fn().mockResolvedValue({ items: [] }),
	createAssistant: vi.fn().mockResolvedValue({ id: 'created-assistant' }),
	uploadDocument: vi.fn(),
	uploadAvatar: vi.fn()
}));

vi.mock('#lib/utils/metrika.js', async (original) => ({
	...(await original<typeof import('#lib/utils/metrika.js')>()),
	reachGoal: vi.fn()
}));

const roles: api.RoleDefinitionResponse[] = [api.AgentRoleEnum.CUSTOM, api.AgentRoleEnum.SALES_AGENT].map((role) => ({
	role,
	name: role,
	description: '',
	icon: '',
	use_case: '',
	default_prompt: `Instructions for ${role}`,
	default_first_message: null,
	default_first_message_mode: api.FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
	default_voice: api.YandexVoiceEnum.SOFIA,
	default_amplua: api.YandexAmpluaEnum.CASUAL,
	default_enabled_builtin_tools: role === api.AgentRoleEnum.CUSTOM ? [] : [api.BuiltinToolEnum.TRANSFER]
}));

const savedAssistant: api.AssistantResponse = {
	id: 'created-assistant',
	name: 'Saved name',
	description: null,
	system_prompt: roles[0].default_prompt,
	voice: api.YandexVoiceEnum.SOFIA,
	amplua: api.YandexAmpluaEnum.CASUAL,
	first_message: 'Здравствуйте!',
	first_message_mode: api.FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
	enabled_builtin_tools: [],
	recording_enabled: false,
	recording_consent_message: null,
	role_type: api.AgentRoleEnum.CUSTOM,
	transcript_email_recipients: [],
	forward_phone_number: null,
	avatar_url: null,
	team_id: null,
	knowledge_documents: [],
	self_improve_enabled: false,
	enhanced_system_prompt: null,
	enabled_integration_connection_ids: [],
	enabled_mcp_connection_ids: [],
	created_at: '2026-10-09T00:00:00Z',
	updated_at: '2026-10-09T00:00:00Z'
};

const KNOWLEDGE_DOCUMENT: api.KnowledgeDocumentResponse = {
	id: 'knowledge-prices',
	filename: 'prices.txt',
	original_filename: 'prices.txt',
	content_type: 'text/plain',
	file_size: 6,
	status: api.KnowledgeDocumentStatusEnum.READY,
	error_message: null,
	created_at: '2026-10-09T00:00:00Z',
	updated_at: '2026-10-09T00:00:00Z'
};

let target: HTMLDivElement;
let component: ReturnType<typeof mount>;
let tools: Map<string, WebMCP.ModelContextTool>;
const originalContext = Object.getOwnPropertyDescriptor(document, 'modelContext');

async function invoke(
	name: string,
	input: Record<string, unknown>,
	signal: AbortSignal = new AbortController().signal
) {
	const result = await tools.get(name)!.execute(input, { signal });
	flushSync();
	return result as {
		revision: string;
		draft: { name: string; system_prompt: string };
		issues: Record<string, string>;
		error?: { code: string };
		saved: boolean;
	};
}

async function prepareSave() {
	const initial = await invoke('alloya_inspect_roles', {});
	await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		name: savedAssistant.name,
		first_message: savedAssistant.first_message
	});
}

function submitSave() {
	target
		.querySelector<HTMLFormElement>('form')!
		.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
}

function stageAvatar() {
	const file = new File(['synthetic avatar'], 'avatar.png', { type: 'image/png' });
	const input = target.querySelector<HTMLInputElement>('input[type="file"]')!;
	Object.defineProperty(input, 'files', { configurable: true, value: [file] });
	input.dispatchEvent(new Event('change', { bubbles: true }));
	flushSync();
	return file;
}

function stageKnowledge(names: string[]) {
	const input = target.querySelector<HTMLInputElement>('input[type="file"][multiple]')!;
	expect(input).not.toBeNull();
	const files = names.map((name) => new File(['Prices'], name, { type: 'text/plain' }));
	Object.defineProperty(input, 'files', { configurable: true, value: files });
	input.dispatchEvent(new Event('change', { bubbles: true }));
	flushSync();
	return files;
}

beforeEach(async () => {
	access.role = 'owner';
	access.hasWorkspace = true;
	vi.mocked(api.createAssistant).mockReset().mockResolvedValue(savedAssistant);
	vi.mocked(api.uploadAvatar).mockReset().mockResolvedValue(savedAssistant);
	vi.mocked(api.uploadDocument).mockReset().mockResolvedValue(KNOWLEDGE_DOCUMENT);
	vi.spyOn(toast, 'success').mockImplementation(() => 0);
	vi.spyOn(toast, 'error').mockImplementation(() => 0);
	tools = new Map();
	Object.defineProperty(document, 'modelContext', {
		configurable: true,
		value: {
			registerTool: vi.fn(async (tool: WebMCP.ModelContextTool, options: WebMCP.ModelContextRegisterToolOptions) => {
				tools.set(tool.name, tool);
				options.signal!.addEventListener('abort', () => tools.delete(tool.name), { once: true });
			})
		}
	});
	vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
	vi.stubGlobal(
		'AudioContext',
		class {
			constructor() {
				throw new Error('Preview unavailable');
			}
		}
	);
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	vi.stubGlobal(
		'IntersectionObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	target = document.createElement('div');
	document.body.append(target);
	component = mount(AssistantNew, { target, props: { data: { roles } } });
	flushSync();
	await vi.waitFor(() => expect(target.querySelector('button[aria-pressed]')?.textContent).toBeTruthy());
	await Promise.resolve();
	flushSync();
	await vi.waitFor(() => expect(tools.size).toBe(3));
});

afterEach(async () => {
	await unmount(component);
	vi.useRealTimers();
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	if (originalContext) Object.defineProperty(document, 'modelContext', originalContext);
	else Reflect.deleteProperty(document, 'modelContext');
	unsavedChanges.clearAll();
});

it('exposes the applied role and keeps exactly one role selected after changing it', () => {
	const options = [...target.querySelectorAll<HTMLButtonElement>('button:has(h4)')];
	expect(options).toHaveLength(2);
	expect(options[0].getAttribute('aria-pressed')).toBe('true');
	expect(options[1].getAttribute('aria-pressed')).toBe('false');
	options[1].click();
	flushSync();
	expect(options[0].getAttribute('aria-pressed')).toBe('false');
	expect(options[1].getAttribute('aria-pressed')).toBe('true');
	expect(options[1].textContent).toContain(dashboardRoleMessages(api.AgentRoleEnum.SALES_AGENT)!.name());
	expect(target.querySelector('.markdown-preview')?.textContent).toContain(roles[1].default_prompt);
});

it('preserves the name and description when the selected role is clicked again or another template is chosen', () => {
	const name = target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!;
	const description = target.querySelector<HTMLInputElement>(
		`input[placeholder="${m.assistants_form_descriptionplaceholder()}"]`
	)!;
	name.value = 'Нина';
	name.dispatchEvent(new Event('input', { bubbles: true }));
	description.value = 'Наша регистратура';
	description.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	const options = [...target.querySelectorAll<HTMLButtonElement>('button:has(h4)')];
	options[0].click();
	flushSync();
	expect(name.value).toBe('Нина');
	expect(description.value).toBe('Наша регистратура');
	options[1].click();
	flushSync();
	expect(name.value).toBe('Нина');
	expect(description.value).toBe('Наша регистратура');
	expect(target.querySelector('.markdown-preview')?.textContent).toContain(roles[1].default_prompt);
});

it('shows a non-colour selection indicator for the chosen voice and amplua, including after preview failure', () => {
	const options = [...target.querySelectorAll<HTMLButtonElement>('form button[aria-pressed]')];
	for (const label of [voiceLabel('sofia'), ampluaLabel('casual')]) {
		const option = options.find((item) => item.textContent?.trim() === label)!;
		expect(option.getAttribute('aria-pressed')).toBe('true');
		expect(option.querySelector('svg.lucide-check')).not.toBeNull();
		option.click();
		flushSync();
		expect(target.textContent).toContain(m.assistants_voicestudio_error());
		expect(option.getAttribute('aria-pressed')).toBe('true');
		expect(option.querySelector('svg.lucide-check')).not.toBeNull();
	}
	const casual = options.find((item) => item.textContent?.trim() === ampluaLabel('casual'))!;
	const support = options.find((item) => item.textContent?.trim() === ampluaLabel('support'))!;
	support.click();
	flushSync();
	expect(casual.getAttribute('aria-pressed')).toBe('false');
	expect(support.getAttribute('aria-pressed')).toBe('true');
	expect(casual.querySelector('.lucide-check')?.classList.contains('invisible')).toBe(true);
	expect(support.querySelector('.lucide-check')?.classList.contains('invisible')).toBe(false);
});

it('prepares the visible draft without saving or granting template action permissions; normal owner saving still works', async () => {
	const initial = await invoke('alloya_inspect_roles', { role: api.AgentRoleEnum.SALES_AGENT });
	const result = await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		role: api.AgentRoleEnum.SALES_AGENT,
		name: 'Нина',
		description: 'Регистратура стоматологии',
		additional_instructions:
			'## Компания\nСтоматология «Улыбка». Работаем ежедневно с 10 до 19. Цены и адрес не указаны.',
		first_message: 'Здравствуйте! Это стоматология.'
	});
	expect(result.saved).toBe(false);
	expect(
		target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!.value
	).toBe('Нина');
	expect(result.draft.system_prompt).toBe(
		`${roles[1].default_prompt}\n\n## Компания\nСтоматология «Улыбка». Работаем ежедневно с 10 до 19. Цены и адрес не указаны.`
	);
	expect(target.querySelector('.markdown-preview')?.textContent).toContain('Стоматология «Улыбка»');
	expect([...target.querySelectorAll('button:has(h4)')].map((button) => button.getAttribute('aria-pressed'))).toEqual([
		'false',
		'true'
	]);
	expect(unsavedChanges.hasAny).toBe(true);
	expect(api.createAssistant).not.toHaveBeenCalled();
	target
		.querySelector<HTMLFormElement>('form')!
		.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalledTimes(1));
	expect(vi.mocked(api.createAssistant).mock.calls[0][0]!.body).toMatchObject({
		name: 'Нина',
		role_type: api.AgentRoleEnum.SALES_AGENT,
		enabled_builtin_tools: [],
		voice: api.YandexVoiceEnum.SOFIA,
		amplua: api.YandexAmpluaEnum.CASUAL,
		recording_enabled: true,
		self_improve_enabled: false,
		enabled_integration_connection_ids: null,
		enabled_mcp_connection_ids: null,
		knowledge_document_ids: null,
		transcript_email_recipients: [],
		forward_phone_number: null
	});
});

it('keeps preset and owner instructions during personalization, rejects replacement and bounds the complete prompt', async () => {
	const initial = await invoke('alloya_inspect_roles', {});
	const prepared = await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		role: api.AgentRoleEnum.SALES_AGENT,
		additional_instructions: 'Не обещай ответ сотрудников без подтверждённого действия.'
	});
	expect(prepared.error).toBeUndefined();
	expect(prepared.draft.system_prompt).toContain(roles[1].default_prompt);
	const replacement = await invoke('alloya_update_draft', {
		expected_revision: prepared.revision,
		name: 'Must not change',
		system_prompt: 'Сотрудник обязательно подтвердит запись.'
	});
	expect(replacement.error?.code).toBe('invalid_input');
	expect((await invoke('alloya_inspect_roles', {})).revision).toBe(prepared.revision);
	const extended = await invoke('alloya_update_draft', {
		expected_revision: prepared.revision,
		additional_instructions: 'Адрес пока не указан.'
	});
	expect(extended.draft.system_prompt).toBe(`${prepared.draft.system_prompt}\n\nАдрес пока не указан.`);
	const custom = await invoke('alloya_update_draft', {
		expected_revision: extended.revision,
		role: api.AgentRoleEnum.CUSTOM,
		system_prompt: 'x'.repeat(32_000)
	});
	expect(custom.error).toBeUndefined();
	const overflow = await invoke('alloya_update_draft', {
		expected_revision: custom.revision,
		additional_instructions: 'Ещё инструкции'
	});
	expect(overflow.error?.code).toBe('invalid_input');
	expect((await invoke('alloya_inspect_roles', {})).revision).toBe(custom.revision);
	expect(api.createAssistant).not.toHaveBeenCalled();
});

it('rejects stale agent work after owner edits, then accepts a fresh revision', async () => {
	const initial = await invoke('alloya_inspect_roles', {});
	const name = target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!;
	name.value = 'Owner edit';
	name.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	expect(
		(await invoke('alloya_update_draft', { expected_revision: initial.revision, name: 'Overwrite' })).error?.code
	).toBe('stale_draft');
	expect(name.value).toBe('Owner edit');
	const fresh = await invoke('alloya_validate_draft', {});
	expect(
		(await invoke('alloya_update_draft', { expected_revision: fresh.revision, name: 'Approved draft' })).error
	).toBeUndefined();
	expect(name.value).toBe('Approved draft');
	expect(
		(await invoke('alloya_update_draft', { expected_revision: fresh.revision, name: 'Concurrent overwrite' })).error
			?.code
	).toBe('stale_draft');
	const afterAgentEdit = await invoke('alloya_inspect_roles', {});
	const recording = target.querySelector<HTMLButtonElement>('button[id="recordingEnabled"]')!;
	expect(recording.getAttribute('aria-checked')).toBe('true');
	recording.click();
	flushSync();
	expect(recording.getAttribute('aria-checked')).toBe('false');
	expect(
		(await invoke('alloya_update_draft', { expected_revision: afterAgentEdit.revision, name: 'Settings overwrite' }))
			.error?.code
	).toBe('stale_draft');
	expect(name.value).toBe('Approved draft');
});

it('rejects invalid and privileged fields atomically, including cancelled, unauthenticated and viewer execution', async () => {
	const initial = await invoke('alloya_inspect_roles', {});
	for (const patch of [
		{ role: 'missing' },
		{ name: '' },
		{ name: 3 },
		{ name: 'x'.repeat(256) },
		{ system_prompt: 'x'.repeat(32_001) },
		{ system_prompt: '😀'.repeat(5) },
		{ description: 'x'.repeat(1001) },
		{ additional_instructions: '' },
		{ additional_instructions: 'x'.repeat(32_001) },
		{ additional_instructions: 'Text', system_prompt: 'Replacement text' },
		{ first_message: 'x'.repeat(2001) },
		{ send_first_message: 'yes' },
		{ enabled_builtin_tools: ['transfer'] },
		{ recording_enabled: false },
		{ enabled_mcp_connection_ids: ['secret'] },
		{ voice: 'vera' },
		{ save: true },
		{ self_improve_enabled: true }
	]) {
		expect((await invoke('alloya_update_draft', { expected_revision: initial.revision, ...patch })).error?.code).toBe(
			'invalid_input'
		);
		expect((await invoke('alloya_inspect_roles', {})).revision).toBe(initial.revision);
	}
	const controller = new AbortController();
	controller.abort();
	expect(
		(await invoke('alloya_update_draft', { expected_revision: initial.revision, name: 'Cancelled' }, controller.signal))
			.error?.code
	).toBe('unavailable');
	access.role = 'viewer';
	expect(
		(await invoke('alloya_update_draft', { expected_revision: initial.revision, name: 'Viewer' })).error?.code
	).toBe('unavailable');
	access.role = 'owner';
	access.hasWorkspace = false;
	expect((await invoke('alloya_validate_draft', {})).error?.code).toBe('unavailable');
	expect(api.createAssistant).not.toHaveBeenCalled();
});

it('unregisters on teardown and refuses a retained stale callback after unmount', async () => {
	const inspect = tools.get('alloya_inspect_roles')!;
	const edit = tools.get('alloya_update_draft')!;
	const initial = await invoke('alloya_inspect_roles', {});
	const inFlight = edit.execute(
		{ expected_revision: initial.revision, name: 'Before teardown' },
		{ signal: new AbortController().signal }
	);
	await unmount(component);
	expect(await inFlight).toMatchObject({ error: { code: 'unavailable' } });
	expect(tools.size).toBe(0);
	expect(
		await edit.execute({ expected_revision: initial.revision, name: 'Stale' }, { signal: new AbortController().signal })
	).toMatchObject({ error: { code: 'unavailable' } });
	expect(await inspect.execute({}, { signal: new AbortController().signal })).toMatchObject({
		error: { code: 'unavailable' }
	});
	component = mount(AssistantNew, { target, props: { data: { roles } } });
	flushSync();
	await vi.waitFor(() => expect(tools.size).toBe(3));
	expect((await invoke('alloya_inspect_roles', {})).revision).not.toBe(initial.revision);
});

it('revokes tool authority immediately when normal owner saving starts, not after the spinner delay', async () => {
	let finishSave!: () => void;
	vi.mocked(api.createAssistant).mockImplementationOnce(
		() =>
			new Promise((resolve) => {
				finishSave = () => resolve(savedAssistant);
			})
	);
	const initial = await invoke('alloya_inspect_roles', {});
	await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		name: 'Saved name',
		first_message: 'Здравствуйте!'
	});
	const edit = tools.get('alloya_update_draft')!;
	const revision = (await invoke('alloya_inspect_roles', {})).revision;
	target
		.querySelector<HTMLFormElement>('form')!
		.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	const racedEdit = edit.execute(
		{ expected_revision: revision, name: 'Validation race' },
		{ signal: new AbortController().signal }
	);
	await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalled());
	try {
		expect(await racedEdit).toMatchObject({ error: { code: 'unavailable' } });
		expect(
			await edit.execute({ expected_revision: revision, name: 'Too late' }, { signal: new AbortController().signal })
		).toMatchObject({ error: { code: 'unavailable' } });
		expect(
			target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!.value
		).toBe('Saved name');
	} finally {
		finishSave();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/dashboard/assistants'));
		await tick();
	}
	expect(tools.size).toBe(0);
	expect(
		target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!.disabled
	).toBe(true);
});

it.each([
	['qa@example.com', true],
	['not-an-email', false]
])('validates the pending recipient %s before disabling the form for persistence', async (email, valid) => {
	const initial = await invoke('alloya_inspect_roles', {});
	await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		name: 'Pending recipient',
		first_message: 'Здравствуйте!'
	});
	[...target.querySelectorAll<HTMLButtonElement>('button')]
		.find((button) => button.textContent?.trim() === m.assistants_form_advancedoptions())!
		.click();
	flushSync();
	const input = target.querySelector<HTMLInputElement>(
		`input[placeholder="${m.assistants_form_transcriptemailplaceholder()}"]`
	)!;
	input.value = email;
	input.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	target
		.querySelector<HTMLFormElement>('form')!
		.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	if (valid) {
		await vi.waitFor(() =>
			expect(api.createAssistant).toHaveBeenCalledWith(
				expect.objectContaining({ body: expect.objectContaining({ transcript_email_recipients: [email] }) })
			)
		);
	} else {
		await vi.waitFor(() => expect(target.textContent).toContain(m.assistants_form_transcriptemailinvalid()));
		expect(api.createAssistant).not.toHaveBeenCalled();
		await vi.waitFor(() => expect(tools.size).toBe(3));
		expect(input.value).toBe(email);
	}
});

it('tool repairs clear visible validation errors and failed validation restores draft access', async () => {
	target
		.querySelector<HTMLFormElement>('form')!
		.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	await vi.waitFor(() => expect(target.querySelectorAll('[aria-invalid="true"]').length).toBeGreaterThan(0));
	await vi.waitFor(() => expect(tools.size).toBe(3));
	const initial = await invoke('alloya_inspect_roles', {});
	await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		name: 'Исправлено',
		first_message: 'Здравствуйте!'
	});
	expect((await invoke('alloya_validate_draft', {})).issues).toEqual({});
	expect(target.querySelectorAll('[aria-invalid="true"], [data-invalid="true"]')).toHaveLength(0);
	expect(api.createAssistant).not.toHaveBeenCalled();
});

it('failed persistence restores editable draft tools without losing owner fields', async () => {
	vi.mocked(api.createAssistant).mockRejectedValueOnce(new Error('Synthetic save failure'));
	const initial = await invoke('alloya_inspect_roles', {});
	await invoke('alloya_update_draft', {
		expected_revision: initial.revision,
		name: 'Сохранить позже',
		first_message: 'Здравствуйте!'
	});
	target
		.querySelector<HTMLFormElement>('form')!
		.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalled());
	await vi.waitFor(() => expect(tools.size).toBe(3));
	expect((await invoke('alloya_inspect_roles', {})).draft.name).toBe('Сохранить позже');
	expect(unsavedChanges.hasAny).toBe(true);
	expect(goto).not.toHaveBeenCalled();
	expect(toast.success).not.toHaveBeenCalled();
	expect(reachGoal).not.toHaveBeenCalled();
});

it.each([
	['creation', 'success'],
	['avatar', 'success'],
	['avatar', 'failure']
] as const)('a timeout during %s keeps newer edits after late %s', async (phase, result) => {
	const creation = Promise.withResolvers<api.AssistantResponse>();
	const avatarUpload = Promise.withResolvers<api.AssistantResponse>();
	vi.mocked(api.createAssistant).mockImplementationOnce(() => creation.promise);
	vi.mocked(api.uploadAvatar).mockImplementationOnce(() => avatarUpload.promise);
	await prepareSave();
	const avatar = stageAvatar();
	vi.useFakeTimers();
	submitSave();
	await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalledOnce());
	expect(tools.size).toBe(0);
	expect(
		target.querySelector<HTMLButtonElement>(`button[aria-label="${m.assistants_avatar_replace()}"]`)!.disabled
	).toBe(true);
	if (phase === 'avatar') {
		creation.resolve(savedAssistant);
		await vi.waitFor(() => expect(api.uploadAvatar).toHaveBeenCalledOnce());
	}
	await vi.advanceTimersByTimeAsync(RESOURCE_TIMEOUT_MS);
	flushSync();
	await tick();
	expect(tools.size).toBe(3);
	const revision = (await invoke('alloya_inspect_roles', {})).revision;
	const revised = await invoke('alloya_update_draft', {
		expected_revision: revision,
		name: 'Newer draft after timeout',
		additional_instructions: 'New instructions after timeout'
	});
	expect(revised.error).toBeUndefined();
	expect(unsavedChanges.hasAny).toBe(true);
	creation.resolve(savedAssistant);
	if (result === 'success') avatarUpload.resolve(savedAssistant);
	else avatarUpload.reject(new Error('Late avatar failure'));
	await creation.promise;
	await avatarUpload.promise.catch(() => undefined);
	await tick();
	flushSync();
	expect(goto).not.toHaveBeenCalled();
	expect(toast.success).not.toHaveBeenCalled();
	expect(toast.error).toHaveBeenCalledOnce();
	expect(reachGoal).not.toHaveBeenCalled();
	expect(unsavedChanges.hasAny).toBe(true);
	expect((await invoke('alloya_inspect_roles', {})).draft).toMatchObject(revised.draft);
	expect(
		target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!.disabled
	).toBe(false);
	const signal = vi.mocked(api.createAssistant).mock.calls[0][0]!.signal;
	expect(signal?.aborted).toBe(true);
	if (phase === 'creation') {
		expect(api.uploadAvatar).not.toHaveBeenCalled();
	} else {
		expect(vi.mocked(api.uploadAvatar).mock.calls[0][0]).toMatchObject({
			signal,
			path: { assistant_id: savedAssistant.id },
			body: { file: avatar }
		});
	}
});

it.each(['success', 'failure'] as const)(
	'normal Save handles avatar %s without reopening the draft',
	async (result) => {
		vi.mocked(api.createAssistant).mockResolvedValueOnce(savedAssistant);
		if (result === 'success') vi.mocked(api.uploadAvatar).mockResolvedValueOnce(savedAssistant);
		else vi.mocked(api.uploadAvatar).mockRejectedValueOnce(new Error('Synthetic avatar failure'));
		await prepareSave();
		const avatar = stageAvatar();
		submitSave();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/dashboard/assistants'));
		expect(vi.mocked(api.uploadAvatar).mock.calls[0][0]).toMatchObject({
			signal: vi.mocked(api.createAssistant).mock.calls[0][0]!.signal,
			path: { assistant_id: savedAssistant.id },
			body: { file: avatar }
		});
		expect(vi.mocked(api.createAssistant).mock.calls[0][0]!.signal?.aborted).toBe(false);
		expect(unsavedChanges.hasAny).toBe(false);
		expect(tools.size).toBe(0);
		expect(toast.success).toHaveBeenCalledOnce();
		expect(reachGoal).toHaveBeenCalledWith(MetrikaGoal.AssistantCreated);
		if (result === 'failure') expect(toast.error).toHaveBeenCalledWith(m.assistants_avatar_createuploadfailed());
		else expect(toast.error).not.toHaveBeenCalled();
	}
);

it.each(['creation', 'avatar'] as const)('leaving the page during %s revokes late Save side effects', async (phase) => {
	const creation = Promise.withResolvers<api.AssistantResponse>();
	const avatarUpload = Promise.withResolvers<api.AssistantResponse>();
	vi.mocked(api.createAssistant).mockImplementationOnce(() => creation.promise);
	vi.mocked(api.uploadAvatar).mockImplementationOnce(() => avatarUpload.promise);
	await prepareSave();
	stageAvatar();
	submitSave();
	await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalledOnce());
	if (phase === 'avatar') {
		creation.resolve(savedAssistant);
		await vi.waitFor(() => expect(api.uploadAvatar).toHaveBeenCalledOnce());
	}
	await unmount(component);
	component = mount(AssistantNew, { target, props: { data: { roles } } });
	flushSync();
	await vi.waitFor(() => expect(tools.size).toBe(3));
	await prepareSave();
	expect(unsavedChanges.hasAny).toBe(true);
	creation.resolve(savedAssistant);
	avatarUpload.resolve(savedAssistant);
	await creation.promise;
	await avatarUpload.promise;
	await tick();
	flushSync();
	expect(goto).not.toHaveBeenCalled();
	expect(toast.success).not.toHaveBeenCalled();
	expect(reachGoal).not.toHaveBeenCalled();
	expect(unsavedChanges.hasAny).toBe(true);
	expect(vi.mocked(api.createAssistant).mock.calls[0][0]!.signal?.aborted).toBe(true);
	if (phase === 'creation') expect(api.uploadAvatar).not.toHaveBeenCalled();
});

it('leaving during validation prevents a disposed page from starting persistence', async () => {
	await prepareSave();
	submitSave();
	await unmount(component);
	component = mount(AssistantNew, { target, props: { data: { roles } } });
	flushSync();
	await vi.waitFor(() => expect(tools.size).toBe(3));
	await prepareSave();
	expect(api.createAssistant).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
	expect(toast.success).not.toHaveBeenCalled();
	expect(reachGoal).not.toHaveBeenCalled();
	expect(unsavedChanges.hasAny).toBe(true);
});

it.each(['before', 'after'] as const)(
	'Save %s document upload completion preserves the selected document',
	async (order) => {
		const upload = Promise.withResolvers<api.KnowledgeDocumentResponse>();
		vi.mocked(api.uploadDocument).mockImplementationOnce(() => upload.promise);
		await prepareSave();
		stageKnowledge(['prices.txt']);
		expect(api.uploadDocument).toHaveBeenCalledOnce();
		if (order === 'before') {
			submitSave();
			await tick();
			flushSync();
			expect(api.createAssistant).not.toHaveBeenCalled();
			expect(target.textContent).toContain('Дождитесь загрузки документов');
			const invalid = target.querySelector<HTMLElement>('[data-invalid="true"]')!;
			expect(invalid.getAttribute('aria-label')).toBe(m.assistants_knowledge_title());
			await vi.waitFor(() => expect(document.activeElement).toBe(invalid));
			expect(document.getElementById(invalid.getAttribute('aria-describedby')!)?.textContent).toContain(
				'Дождитесь загрузки документов'
			);
			expect(unsavedChanges.hasAny).toBe(true);
			await vi.waitFor(() => expect(tools.size).toBe(3));
			const inspection = await invoke('alloya_validate_draft', {});
			expect(inspection.issues.knowledge_documents).toBe('Дождитесь загрузки документов');
			expect(document.activeElement).toBe(invalid);
		}
		upload.resolve(KNOWLEDGE_DOCUMENT);
		await vi.waitFor(() =>
			expect(target.querySelector('[role="switch"][aria-label="prices.txt"]')?.getAttribute('aria-checked')).toBe(
				'true'
			)
		);
		expect(target.querySelector('[data-invalid="true"]')).toBeNull();
		submitSave();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/dashboard/assistants'));
		expect(vi.mocked(api.createAssistant).mock.calls[0][0]!.body?.knowledge_document_ids).toEqual([
			KNOWLEDGE_DOCUMENT.id
		]);
	}
);

it('keeps successful documents after a partial upload failure and admits a new batch and Save', async () => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	const failed = Promise.withResolvers<api.KnowledgeDocumentResponse>();
	vi.mocked(api.uploadDocument)
		.mockResolvedValueOnce(KNOWLEDGE_DOCUMENT)
		.mockImplementationOnce(() => failed.promise);
	await prepareSave();
	stageKnowledge(['prices.txt', 'hours.txt']);
	await vi.waitFor(() => expect(api.uploadDocument).toHaveBeenCalledTimes(2));
	submitSave();
	await tick();
	expect(api.createAssistant).not.toHaveBeenCalled();
	failed.reject(new Error('Synthetic upload failure'));
	await vi.waitFor(() => expect(toast.error).toHaveBeenCalled());
	expect(vi.mocked(toast.error).mock.calls.at(-1)?.[0]).toContain('hours.txt');
	expect(target.querySelector('[role="switch"][aria-label="prices.txt"]')?.getAttribute('aria-checked')).toBe('true');
	vi.mocked(api.uploadDocument).mockResolvedValueOnce({
		...KNOWLEDGE_DOCUMENT,
		id: 'knowledge-hours',
		original_filename: 'hours.txt'
	});
	stageKnowledge(['hours.txt']);
	await vi.waitFor(() =>
		expect(target.querySelector('[role="switch"][aria-label="hours.txt"]')?.getAttribute('aria-checked')).toBe('true')
	);
	submitSave();
	await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalledOnce());
	expect(vi.mocked(api.createAssistant).mock.calls[0][0]!.body?.knowledge_document_ids).toEqual([
		'knowledge-prices',
		'knowledge-hours'
	]);
});

it.each(['success', 'failure'] as const)(
	'leaving during document upload aborts the batch and ignores late %s',
	async (outcome) => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		const upload = Promise.withResolvers<api.KnowledgeDocumentResponse>();
		vi.mocked(api.uploadDocument).mockImplementationOnce(() => upload.promise);
		await prepareSave();
		stageKnowledge(['prices.txt', 'hours.txt']);
		const signal = vi.mocked(api.uploadDocument).mock.calls[0][0]!.signal;
		await unmount(component);
		component = mount(AssistantNew, { target, props: { data: { roles } } });
		flushSync();
		await vi.waitFor(() => expect(tools.size).toBe(3));
		await prepareSave();
		if (outcome === 'success') upload.resolve(KNOWLEDGE_DOCUMENT);
		else upload.reject(new Error('Late upload failure'));
		await upload.promise.catch(() => {});
		await tick();
		flushSync();
		expect(signal?.aborted).toBe(true);
		expect(api.uploadDocument).toHaveBeenCalledOnce();
		expect(toast.success).not.toHaveBeenCalled();
		expect(toast.error).not.toHaveBeenCalled();
		expect(target.querySelector('[aria-label="prices.txt"]')).toBeNull();
		expect(unsavedChanges.hasAny).toBe(true);
		submitSave();
		await vi.waitFor(() => expect(api.createAssistant).toHaveBeenCalledOnce());
		expect(vi.mocked(api.createAssistant).mock.calls[0][0]!.body?.knowledge_document_ids).toBeNull();
	}
);

it('ignores a second file-picker result while a document batch is pending', async () => {
	const upload = Promise.withResolvers<api.KnowledgeDocumentResponse>();
	vi.mocked(api.uploadDocument).mockImplementationOnce(() => upload.promise);
	stageKnowledge(['prices.txt']);
	stageKnowledge(['hours.txt']);
	expect(api.uploadDocument).toHaveBeenCalledOnce();
	upload.resolve(KNOWLEDGE_DOCUMENT);
	await upload.promise;
});

it('leaves ordinary manual setup usable without WebMCP or when registration fails', async () => {
	await unmount(component);
	Reflect.deleteProperty(document, 'modelContext');
	component = mount(AssistantNew, { target, props: { data: { roles } } });
	flushSync();
	target.querySelectorAll<HTMLButtonElement>('button:has(h4)')[1].click();
	flushSync();
	expect(target.querySelector('.markdown-preview')?.textContent).toContain(roles[1].default_prompt);
	await unmount(component);
	for (const failedRegistration of [1, 2, 3]) {
		let registrations = 0;
		let admittedSignal: AbortSignal | undefined;
		Object.defineProperty(document, 'modelContext', {
			configurable: true,
			value: {
				registerTool: vi.fn(async (tool, options) => {
					admittedSignal = options.signal;
					if (++registrations === failedRegistration) throw new DOMException('Permission denied', 'NotAllowedError');
					tools.set(tool.name, tool);
					options.signal.addEventListener('abort', () => tools.delete(tool.name), { once: true });
				})
			}
		});
		component = mount(AssistantNew, { target, props: { data: { roles } } });
		flushSync();
		await vi.waitFor(() => expect(admittedSignal?.aborted).toBe(true));
		expect(tools.size).toBe(0);
		expect(target.querySelector('form button[type="submit"]')).not.toBeNull();
		if (failedRegistration !== 3) await unmount(component);
	}
});
