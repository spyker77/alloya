// Mirrors backend src/security/destination_filter.py — keep in sync. The backend is authoritative;
// this copy exists only for instant inline form feedback before a request is made.
const ALLOWED_COUNTRIES: { prefix: string; premiumPrefixes: string[] }[] = [
	{ prefix: '+7', premiumPrefixes: ['+7803', '+7804', '+7809'] },
	{ prefix: '+375', premiumPrefixes: [] }
];

export const ALLOWED_CALL_PREFIXES = ALLOWED_COUNTRIES.map((c) => c.prefix);

// Mirrors schemas.dial E164 pattern; fail closed on a non-E164 string so the prefix check can't be
// bypassed by malformed input (the backend remains authoritative).
const E164 = /^\+[1-9]\d{6,14}$/;

export function blockedDestinationReason(phone: string): 'country' | 'premium' | null {
	if (!E164.test(phone)) return 'country';
	const matched = ALLOWED_COUNTRIES.find((c) => phone.startsWith(c.prefix));
	if (!matched) return 'country';
	if (matched.premiumPrefixes.some((p) => phone.startsWith(p))) return 'premium';
	return null;
}
