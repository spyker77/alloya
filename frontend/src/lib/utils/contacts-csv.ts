import { parse } from 'csv-parse/browser/esm/sync';
import * as m from '#lib/i18n/messages-dashboard.js';
import { MAX_CAMPAIGN_CONTACTS } from '#lib/constants.js';
import { blockedDestinationReason } from './destination';
import { isValidE164 } from './format';

export interface CampaignCsvContact {
	phone: string;
	name?: string | null;
}

export type ParseContactsCsvResult = { valid: true; data: CampaignCsvContact[] } | { valid: false; error: string };

export function parseContactsCsv(text: string): ParseContactsCsvResult {
	let rows: string[][];
	try {
		rows = parse(text, { skip_empty_lines: true, trim: true, relax_column_count: true, bom: true });
	} catch {
		return { valid: false, error: m.campaigns_form_csvmalformed() };
	}

	if (rows.length === 0) {
		return { valid: false, error: m.campaigns_form_csvempty() };
	}

	if (rows.length > MAX_CAMPAIGN_CONTACTS) {
		return {
			valid: false,
			error: m.campaigns_form_csvtoomanycontacts({ max: MAX_CAMPAIGN_CONTACTS.toLocaleString('ru-RU') })
		};
	}

	const contacts: CampaignCsvContact[] = [];
	const seenPhones = new Set<string>();

	for (let i = 0; i < rows.length; i++) {
		const phone = rows[i][0] ?? '';
		const contactName = rows[i][1] || undefined;

		if (!isValidE164(phone)) {
			return { valid: false, error: m.campaigns_form_csvinvalidphone({ line: i + 1, phone }) };
		}

		if (blockedDestinationReason(phone)) {
			return { valid: false, error: m.campaigns_form_csvblockeddestination({ line: i + 1, phone }) };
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
