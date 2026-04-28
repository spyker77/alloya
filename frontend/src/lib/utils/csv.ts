/** Escape a cell value for RFC 4180 CSV: double internal quotes and wrap in quotes. */
export function escapeCsvCell(value: string): string {
	return `"${value.replace(/"/g, '""')}"`;
}

// UTF-8 byte-order mark. Prepending it to the CSV string makes Excel for
// Windows recognize the file as UTF-8 instead of falling back to the
// system codepage (Windows-1251 in RU locale), which would render
// Cyrillic headers as ÐÐ°ÑÐ° / Длительность gibberish. macOS Numbers and
// LibreOffice handle the BOM transparently; the Blob's MIME type alone
// is not consulted by Excel once the file is on disk.
const UTF8_BOM = '﻿';

/** Build a CSV string from headers and rows with proper RFC 4180 escaping.
 *
 * Output is prefixed with a UTF-8 BOM (so Excel opens Cyrillic correctly)
 * and uses CRLF line endings per RFC 4180 §2.1. Both headers and body
 * cells go through ``escapeCsvCell`` — never assume future column names
 * stay free of commas or quotes.
 */
export function buildCsv(headers: string[], rows: string[][]): string {
	const escapedHeader = headers.map(escapeCsvCell).join(',');
	const escapedRows = rows.map((row) => row.map(escapeCsvCell).join(','));
	return UTF8_BOM + [escapedHeader, ...escapedRows].join('\r\n');
}
