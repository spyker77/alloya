import * as m from '$lib/i18n/messages-dashboard';
import { MAX_CAMPAIGN_CONTACTS } from '$lib/constants';
import { blockedDestinationReason } from './destination';
import { isValidE164 } from './format';

export interface CampaignCsvContact {
	phone: string;
	name?: string | null;
}

export type ParseContactsCsvResult = { valid: true; data: CampaignCsvContact[] } | { valid: false; error: string };

export function parseContactsCsv(text: string): ParseContactsCsvResult {
	const lines = text
		.trim()
		.split('\n')
		.filter((line) => line.trim());

	if (lines.length === 0) {
		return { valid: false, error: m.campaigns_form_csvempty() };
	}

	if (lines.length > MAX_CAMPAIGN_CONTACTS) {
		return {
			valid: false,
			error: m.campaigns_form_csvtoomanycontacts({ max: MAX_CAMPAIGN_CONTACTS.toLocaleString('ru-RU') })
		};
	}

	const contacts: CampaignCsvContact[] = [];
	const seenPhones = new Set<string>();

	for (let i = 0; i < lines.length; i++) {
		const line = lines[i].trim();
		if (!line) continue;

		const parts = line.split(',').map((p) => p.trim());
		const phone = parts[0];
		const contactName = parts[1] || undefined;

		if (!isValidE164(phone)) {
			return {
				valid: false,
				error: m.campaigns_form_csvinvalidphone({ line: i + 1, phone })
			};
		}

		if (blockedDestinationReason(phone)) {
			return {
				valid: false,
				error: m.campaigns_form_csvblockeddestination({ line: i + 1, phone })
			};
		}

		if (seenPhones.has(phone)) continue;
		seenPhones.add(phone);

		contacts.push({ phone, name: contactName });
	}

	if (contacts.length === 0) {
		return { valid: false, error: m.campaigns_form_csvnocontacts() };
	}

	return { valid: true, data: contacts };
}
