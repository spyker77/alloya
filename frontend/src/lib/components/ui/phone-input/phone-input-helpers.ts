import { AsYouType, parsePhoneNumberFromString, getCountryCallingCode, type CountryCode } from 'libphonenumber-js/min';

export function stripPrefixes(raw: string, country: CountryCode): string {
	const callingCodeDigits = getCountryCallingCode(country);
	let digits = raw.replace(/\D/g, '');
	if (digits.startsWith(callingCodeDigits)) {
		digits = digits.slice(callingCodeDigits.length);
	} else if (country === 'RU' && digits.startsWith('8') && digits.length >= 11) {
		// Russian "8" trunk-prefix synonym for "+7" — old habit, still common when copy-pasting
		// from contacts apps. Treat 8XXXXXXXXXX as +7XXXXXXXXXX.
		digits = digits.slice(1);
	}
	return digits;
}

export function formatNational(national: string, country: CountryCode): string {
	return new AsYouType(country).input(national);
}

export function deriveDisplay(e164: string, country: CountryCode): string {
	if (!e164) return '';
	const parsed = parsePhoneNumberFromString(e164);
	return parsed ? formatNational(parsed.nationalNumber, country) : e164;
}

export function canonicalize(display: string, country: CountryCode): string {
	const callingCodeDigits = getCountryCallingCode(country);
	const national = stripPrefixes(display, country);
	const parsed = parsePhoneNumberFromString(national, country);
	return parsed?.format('E.164') ?? (national ? `+${callingCodeDigits}${national}` : '');
}

export function countDigitsBefore(s: string, position: number): number {
	let n = 0;
	const end = Math.min(position, s.length);
	for (let i = 0; i < end; i++) {
		const c = s.charCodeAt(i);
		if (c >= 48 && c <= 57) n++;
	}
	return n;
}

export function positionAtDigitCount(s: string, digitCount: number): number {
	if (digitCount <= 0) return 0;
	let n = 0;
	for (let i = 0; i < s.length; i++) {
		if (n === digitCount) return i;
		const c = s.charCodeAt(i);
		if (c >= 48 && c <= 57) n++;
	}
	return s.length;
}
