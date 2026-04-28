/**
 * Test setup and shared utilities.
 *
 * - Global setup/teardown (runs for every test file via vitest.config.ts setupFiles)
 * - Mock factories for domain objects
 */

import { vi, beforeEach, afterEach } from 'vitest';
import type { AssistantResponse as Assistant, CallResponse as Call, UserResponse } from '$lib/api/generated';

// ============================================
// Global Setup
// ============================================

beforeEach(() => {
	vi.clearAllMocks();
});

afterEach(() => {
	vi.restoreAllMocks();
});

// ============================================
// Mock Factories
// ============================================

export function createMockUser(overrides: Partial<UserResponse> = {}): UserResponse {
	return {
		id: `user-${Math.random().toString(36).slice(2, 11)}`,
		email: `test-${Date.now()}@example.com`,
		name: 'Test User',
		is_active: true,
		workspace_id: `workspace-${Math.random().toString(36).slice(2, 11)}`,
		workspace_role: 'owner',
		last_login_at: new Date().toISOString(),
		test_call_number: null,
		created_at: new Date().toISOString(),
		updated_at: new Date().toISOString(),
		...overrides
	};
}

export function createMockAssistant(overrides: Partial<Assistant> = {}): Assistant {
	return {
		id: `assistant-${Math.random().toString(36).slice(2, 11)}`,
		name: `Test Assistant ${Date.now()}`,
		description: null,
		system_prompt: 'You are a helpful AI assistant.',
		llm_model: 'gpt-realtime-1.5',
		temperature: 0.7,
		vad_mode: 'medium',
		silence_timeout_seconds: 10,
		max_duration_seconds: 300,
		voice: 'alloy',
		language: 'en',
		tools: [],
		enabled_builtin_tools: [],
		first_message_mode: 'user-speaks-first',
		first_message: null,
		voicemail_detection: false,
		voicemail_action: 'hangup',
		voicemail_message: null,
		recording_enabled: false,
		recording_consent_message: null,
		transcript_email_recipients: [],
		role_type: 'custom',
		forward_phone_number: null,
		knowledge_documents: [],
		avatar_url: null,
		enabled_integration_connection_ids: null,
		self_improve_enabled: false,
		enhanced_system_prompt: null,
		auto_retry_enabled: false,
		auto_retry_max_attempts: 3,
		auto_retry_delay_minutes: 60,
		created_at: new Date().toISOString(),
		updated_at: new Date().toISOString(),
		...overrides
	};
}

export function createMockCall(overrides: Partial<Call> = {}): Call {
	return {
		id: `call-${Math.random().toString(36).slice(2, 11)}`,
		direction: 'outgoing',
		called_number: '+14155551234',
		outgoing_number: '+14155550000',
		answered_by: null,
		status: 'completed',
		call_sid: `CA${Math.random().toString(36).slice(2, 34)}`,
		scheduled_at: null,
		started_at: new Date().toISOString(),
		ended_at: new Date().toISOString(),
		end_call_reason: 'user_hangup',
		summary: 'Test call summary',
		sentiment: 'neutral',
		sentiment_score: 0.5,
		mood_curve: null,
		outcome: null,
		outcome_summary: null,
		outcome_extracted_data: null,
		recording_peaks: null,
		recording_duration: null,
		duration: 60,
		billed_cost: 0.05,
		currency: 'EUR',
		latency: null,
		messages: [],
		error: null,
		assistant_id: null,
		assistant_config: null,
		created_at: new Date().toISOString(),
		updated_at: new Date().toISOString(),
		...overrides
	};
}
