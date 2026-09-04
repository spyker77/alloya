import { isValidE164 } from './format';
const ALLOWED_COUNTRIES: { prefix: string; premiumPrefixes: string[] }[] = [
	{ prefix: '+7', premiumPrefixes: ['+7803', '+7804', '+7809'] },
	{ prefix: '+375', premiumPrefixes: [] }
];

export const ALLOWED_CALL_PREFIXES = ALLOWED_COUNTRIES.map((c) => c.prefix);

export function blockedDestinationReason(phone: string): 'country' | 'premium' | null {
	if (!isValidE164(phone)) return 'country';
	const matched = ALLOWED_COUNTRIES.find((c) => phone.startsWith(c.prefix));
	if (!matched) return 'country';
	if (matched.premiumPrefixes.some((p) => phone.startsWith(p))) return 'premium';
	return null;
}
