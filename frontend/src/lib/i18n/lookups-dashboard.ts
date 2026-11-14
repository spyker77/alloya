import type { CallStatusEnum, EndCallReasonEnum } from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import { formatCostMinor } from '#lib/utils/index.js';
import {
	CallStatus,
	EndCallReason,
	PaymentStatus,
	type PaymentStatusType,
	SubscriptionStatus,
	type SubscriptionStatusType
} from '#lib/constants.js';

const CAMPAIGN_STATUS = {
	completed: m.campaigns_status_completed,
	draft: m.campaigns_status_draft,
	paused: m.campaigns_status_paused,
	running: m.campaigns_status_running,
	scheduled: m.campaigns_status_scheduled,
	stopped: m.campaigns_status_stopped
} as const;

export function campaignStatusLabel(status: string) {
	return CAMPAIGN_STATUS[status as keyof typeof CAMPAIGN_STATUS]?.() ?? status;
}

const CALL_STATUS = {
	cancelled: m.calls_status_cancelled,
	completed: m.calls_status_completed,
	error: m.calls_status_error,
	processing: m.calls_status_processing,
	queued: m.calls_status_queued,
	rejected: m.calls_status_rejected,
	scheduled: m.calls_status_scheduled
} as const satisfies Record<CallStatusEnum, () => string>;

export function journalStatus(call: { status: CallStatusEnum; end_call_reason?: EndCallReasonEnum | null }) {
	const reason = call.end_call_reason;
	if (
		call.status === CallStatus.COMPLETED &&
		(reason === EndCallReason.BUSY ||
			reason === EndCallReason.NO_ANSWER ||
			reason === EndCallReason.DIAL_REJECTED ||
			reason === EndCallReason.DIAL_UNAVAILABLE ||
			reason === EndCallReason.SIP_TRUNK_FAILURE)
	)
		return reason;
	return call.status;
}

export function callStatusLabel(status: string) {
	return CALL_STATUS[status as keyof typeof CALL_STATUS]?.() ?? callEndReasonLabel(status);
}

const CALL_DIRECTION = {
	incoming: m.calls_direction_incoming,
	incomingCall: m.calls_direction_incomingcall,
	outgoing: m.calls_direction_outgoing,
	outgoingCall: m.calls_direction_outgoingcall
} as const;

export function callDirectionLabel(direction: string) {
	return CALL_DIRECTION[direction as keyof typeof CALL_DIRECTION]?.() ?? direction;
}

const CALL_SENTIMENT = {
	negative: m.calls_sentiment_negative,
	neutral: m.calls_sentiment_neutral,
	positive: m.calls_sentiment_positive
} as const;

export function callSentimentLabel(sentiment: string) {
	return CALL_SENTIMENT[sentiment as keyof typeof CALL_SENTIMENT]?.() ?? sentiment;
}

const CALL_END_REASON = {
	assistant_hangup: m.calls_endreason_assistant_hangup,
	assistant_request: m.calls_endreason_assistant_request,
	dial_rejected: m.calls_endreason_dial_rejected,
	dial_unavailable: m.calls_endreason_dial_unavailable,
	sip_trunk_failure: m.calls_endreason_sip_trunk_failure,
	error: m.calls_endreason_error,
	heartbeat_timeout: m.calls_endreason_heartbeat_timeout,
	max_duration_reached: m.calls_endreason_max_duration_reached,
	media_lost: m.calls_endreason_media_lost,
	silence_timeout: m.calls_endreason_silence_timeout,
	no_answer: m.calls_endreason_no_answer,
	busy: m.calls_endreason_busy,
	unknown: m.calls_endreason_unknown,
	user_hangup: m.calls_endreason_user_hangup
} as const satisfies Record<EndCallReasonEnum, () => string>;

export function callEndReasonLabel(reason: string) {
	return CALL_END_REASON[reason as keyof typeof CALL_END_REASON]?.() ?? reason;
}

const WORKSPACE_ROLE = {
	admin: m.settings_role_admin,
	member: m.settings_role_member,
	owner: m.settings_role_owner,
	viewer: m.settings_role_viewer
} as const;

export function workspaceRoleLabel(role: string) {
	return WORKSPACE_ROLE[role as keyof typeof WORKSPACE_ROLE]?.() ?? role;
}

const DASHBOARD_ROLE = {
	appointment_agent: {
		name: m.assistants_roles_appointment_agent_name,
		description: m.assistants_roles_appointment_agent_description,
		useCase: m.assistants_roles_appointment_agent_usecase
	},
	custom: {
		name: m.assistants_roles_custom_name,
		description: m.assistants_roles_custom_description,
		useCase: m.assistants_roles_custom_usecase
	},
	qualification_agent: {
		name: m.assistants_roles_qualification_agent_name,
		description: m.assistants_roles_qualification_agent_description,
		useCase: m.assistants_roles_qualification_agent_usecase
	},
	reactivation_agent: {
		name: m.assistants_roles_reactivation_agent_name,
		description: m.assistants_roles_reactivation_agent_description,
		useCase: m.assistants_roles_reactivation_agent_usecase
	},
	reminder_agent: {
		name: m.assistants_roles_reminder_agent_name,
		description: m.assistants_roles_reminder_agent_description,
		useCase: m.assistants_roles_reminder_agent_usecase
	},
	sales_agent: {
		name: m.assistants_roles_sales_agent_name,
		description: m.assistants_roles_sales_agent_description,
		useCase: m.assistants_roles_sales_agent_usecase
	},
	satisfaction_agent: {
		name: m.assistants_roles_satisfaction_agent_name,
		description: m.assistants_roles_satisfaction_agent_description,
		useCase: m.assistants_roles_satisfaction_agent_usecase
	},
	support_agent: {
		name: m.assistants_roles_support_agent_name,
		description: m.assistants_roles_support_agent_description,
		useCase: m.assistants_roles_support_agent_usecase
	},
	confirmation_agent: {
		name: m.assistants_roles_confirmation_agent_name,
		description: m.assistants_roles_confirmation_agent_description,
		useCase: m.assistants_roles_confirmation_agent_usecase
	}
} as const;

export function dashboardRoleMessages(role: string) {
	return DASHBOARD_ROLE[role as keyof typeof DASHBOARD_ROLE];
}

const SUBSCRIPTION_STATUS: Record<SubscriptionStatusType, () => string> = {
	[SubscriptionStatus.TRIALING]: m.billing_status_trialing,
	[SubscriptionStatus.ACTIVE]: m.billing_status_active,
	[SubscriptionStatus.PAST_DUE]: m.billing_status_past_due,
	[SubscriptionStatus.CANCELLED]: m.billing_status_cancelled
};

export function subscriptionStatusLabel(status: string): string {
	return SUBSCRIPTION_STATUS[status as SubscriptionStatusType]?.() ?? status;
}

const PAYMENT_STATUS: Record<PaymentStatusType, () => string> = {
	[PaymentStatus.PENDING]: m.billing_status_pending,
	[PaymentStatus.SUCCEEDED]: m.billing_status_succeeded,
	[PaymentStatus.FAILED]: m.billing_status_failed
};

export function paymentStatusLabel(status: string): string {
	return PAYMENT_STATUS[status as PaymentStatusType]?.() ?? status;
}

const LEGAL_FORM = {
	ru_llc: m.settings_legal_form_ru_llc,
	ru_ip: m.settings_legal_form_ru_ip,
	ru_jsc: m.settings_legal_form_ru_jsc,
	ru_nonprofit: m.settings_legal_form_ru_nonprofit,
	by_llc: m.settings_legal_form_by_llc,
	by_ip: m.settings_legal_form_by_ip,
	by_unitary: m.settings_legal_form_by_unitary,
	kz_llp: m.settings_legal_form_kz_llp,
	kz_ip: m.settings_legal_form_kz_ip,
	kz_jsc: m.settings_legal_form_kz_jsc
} as const;

export function legalFormLabel(form: string): string {
	return LEGAL_FORM[form as keyof typeof LEGAL_FORM]?.() ?? form;
}

const INTEGRATION_STATUS = {
	active: m.integrations_status_active,
	disabled: m.integrations_status_disabled,
	error: m.integrations_status_error,
	needs_reauth: m.integrations_status_needs_reauth
} as const;

export function integrationStatusLabel(status: string) {
	return INTEGRATION_STATUS[status as keyof typeof INTEGRATION_STATUS]?.() ?? status;
}

const YANDEX_VOICE_LABELS: Record<string, string> = {
	marina: 'Марина',
	dasha: 'Даша',
	alena: 'Алёна',
	jane: 'Джейн',
	julia: 'Юлия',
	lera: 'Лера',
	masha: 'Маша',
	omazh: 'Омаж',
	ermil: 'Ермил',
	zahar: 'Захар',
	alexander: 'Александр',
	kirill: 'Кирилл',
	anton: 'Антон',
	sofia: 'Софья',
	vera: 'Вера',
	vasily: 'Василий',
	sergey: 'Сергей',
	denis: 'Денис',
	irina: 'Ирина'
};

export function voiceLabel(voice: string): string {
	if (!voice) return '';
	const explicit = YANDEX_VOICE_LABELS[voice.toLowerCase()];
	if (explicit) return explicit;
	return voice.charAt(0).toUpperCase() + voice.slice(1);
}

const AMPLUA_LABELS: Record<string, () => string> = {
	neutral: m.assistants_form_amplua_neutral,
	good: m.assistants_form_amplua_good,
	friendly: m.assistants_form_amplua_friendly,
	strict: m.assistants_form_amplua_strict,
	evil: m.assistants_form_amplua_evil,
	whisper: m.assistants_form_amplua_whisper,
	casual: m.assistants_form_amplua_casual,
	support: m.assistants_form_amplua_support,
	sales: m.assistants_form_amplua_sales,
	formal: m.assistants_form_amplua_formal,
	narrator: m.assistants_form_amplua_narrator
};

export function ampluaLabel(amplua: string): string {
	if (!amplua) return '';
	return AMPLUA_LABELS[amplua]?.() ?? amplua;
}

const messageMap = m as unknown as Record<string, (() => string) | undefined>;

export function translateKey(dotKey: string): string {
	const flatKey = dotKey.replace(/\./g, '_').toLowerCase();
	const fn = messageMap[flatKey];
	if (typeof fn === 'function') return fn();
	if (import.meta.env.DEV) {
		console.warn(`[i18n] Missing translation for key: ${dotKey}`);
	}
	return dotKey;
}

export function callCostLabel(billedCost: number | null | undefined, currency: string | undefined): string {
	if (typeof billedCost !== 'number') return '—';
	return formatCostMinor(billedCost, currency);
}
