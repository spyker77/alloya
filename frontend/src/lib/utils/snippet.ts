export interface SnippetSegment {
	highlighted: boolean;
	text: string;
}

export function parseSnippet(snippet: string): SnippetSegment[] {
	return snippet
		.split(/(<em>[\s\S]*?<\/em>)/g)
		.filter((seg) => seg !== '')
		.map((seg) => {
			const m = seg.match(/^<em>([\s\S]*)<\/em>$/);
			return m ? { highlighted: true, text: m[1] } : { highlighted: false, text: seg };
		});
}
