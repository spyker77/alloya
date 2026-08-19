export function buildFaqJsonLd(items: { question: string; answer: string }[]) {
	return {
		'@context': 'https://schema.org',
		'@type': 'FAQPage',
		mainEntity: items.map((item) => ({
			'@type': 'Question',
			name: item.question,
			acceptedAnswer: { '@type': 'Answer', text: item.answer }
		}))
	};
}

export function buildHowToJsonLd(name: string, steps: { name: string; text: string }[], totalTime = 'PT5M') {
	return {
		'@context': 'https://schema.org',
		'@type': 'HowTo',
		name,
		totalTime,
		step: steps.map((step, index) => ({
			'@type': 'HowToStep',
			position: index + 1,
			name: step.name,
			text: step.text
		}))
	};
}
