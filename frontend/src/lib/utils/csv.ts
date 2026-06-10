import { downloadBlob } from './browser';

export function escapeCsvCell(value: string): string {
	return `"${value.replace(/"/g, '""')}"`;
}

// Excel-on-Windows needs the BOM to recognize UTF-8; without it Cyrillic renders as Windows-1251 gibberish.
const UTF8_BOM = '﻿';

export function buildCsv(headers: string[], rows: string[][]): string {
	const escapedHeader = headers.map(escapeCsvCell).join(',');
	const escapedRows = rows.map((row) => row.map(escapeCsvCell).join(','));
	return UTF8_BOM + [escapedHeader, ...escapedRows].join('\r\n');
}

export function downloadCsv(filename: string, headers: string[], rows: string[][]): void {
	downloadBlob(new Blob([buildCsv(headers, rows)], { type: 'text/csv;charset=utf-8' }), filename);
}
