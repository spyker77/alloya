import { afterEach, beforeEach, vi } from 'vitest';
import type { PhoneNumberResponse, TrialSummaryResponse, UserResponse } from '#lib/api/generated/index.js';

// Global module mocks. Apply to every test file by default; override per-test
// with ``vi.doMock`` (see ``tests/lib/storage.test.ts`` for the SSR pattern).
vi.mock('$app/env', () => ({ browser: true }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/env/public', () => ({
	PUBLIC_SIP_UDP_ENDPOINT: '',
	PUBLIC_EMAIL_DOMAIN: '',
	PUBLIC_BASE_URL: '',
	PUBLIC_BRAND_NAME_RU: '',
	PUBLIC_BRAND_NAME_LATIN: '',
	PUBLIC_LEGAL_ENTITY_NAME: '',
	PUBLIC_LEGAL_ENTITY_INN: '',
	PUBLIC_LEGAL_ENTITY_OGRNIP: '',
	PUBLIC_REGION: '',
	PUBLIC_DEFAULT_CURRENCY: ''
}));

Object.defineProperty(window, 'matchMedia', {
	writable: true,
	value: (query: string): MediaQueryList => ({
		matches: false,
		media: query,
		onchange: null,
		addListener: vi.fn(),
		removeListener: vi.fn(),
		addEventListener: vi.fn(),
		removeEventListener: vi.fn(),
		dispatchEvent: vi.fn()
	})
});

for (const layoutMethod of ['scrollTo', 'scrollIntoView'] as const) {
	if (!(layoutMethod in Element.prototype)) {
		Object.defineProperty(Element.prototype, layoutMethod, { configurable: true, writable: true, value: () => {} });
	}
}

beforeEach(() => {
	vi.clearAllMocks();
});

afterEach(() => {
	vi.restoreAllMocks();
});

let idCounter = 0;
const nextId = (prefix: string) => `${prefix}-${(++idCounter).toString().padStart(4, '0')}`;

const TIMESTAMP = '2026-05-09T00:00:00Z';

export function createMockUser(overrides: Partial<UserResponse> = {}): UserResponse {
	const id = nextId('user');
	return {
		id,
		email: `${id}@example.com`,
		name: 'Test User',
		is_active: true,
		email_verified_at: TIMESTAMP,
		last_login_at: TIMESTAMP,
		memberships: [
			{
				workspace: {
					id: nextId('workspace'),
					name: 'Test Workspace',
					slug: 'test-workspace'
				},
				role: 'owner',
				joined_at: TIMESTAMP
			}
		],
		created_at: TIMESTAMP,
		updated_at: TIMESTAMP,
		...overrides
	};
}

export function createMockTrialSummary(overrides: Partial<TrialSummaryResponse> = {}): TrialSummaryResponse {
	return {
		plan_name: 'Trial',
		included_minutes: 60,
		used_minutes: 5,
		remaining_minutes: 55,
		at_cap: false,
		...overrides
	};
}

export function createMockPhoneNumber(overrides: Partial<PhoneNumberResponse> = {}): PhoneNumberResponse {
	const id = nextId('phone');
	return {
		id,
		phone_number: '+74951234567',
		friendly_name: null,
		workspace_id: nextId('workspace'),
		assistant_id: null,
		provider: 'livekit',
		provider_sid: null,
		source: 'byoc_sip',
		status: 'active',
		capabilities: { voice: true, sms: false },
		country_code: 'RU',
		monthly_fee_minor: 0,
		last_test_at: null,
		last_test_result: null,
		created_at: TIMESTAMP,
		updated_at: TIMESTAMP,
		supports_inbound: false,
		supports_outbound: true,
		sip_uri: 'sip:trunk.mts.ru:5060',
		sip_username: 'u',
		sip_transport: 'udp',
		sip_outbound_proxy: null,
		is_active: true,
		...overrides
	} as PhoneNumberResponse;
}
