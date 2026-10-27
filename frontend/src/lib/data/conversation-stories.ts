import * as m from '#lib/i18n/messages-website.js';

export interface ConversationExample {
	variant: 'request' | 'ready' | 'question' | 'reminder' | 'outbound';
	prompt: () => string;
	title: () => string;
	detail: () => string;
}

export interface IndustryStory {
	image: string;
	examples: [ConversationExample, ConversationExample, ConversationExample, ConversationExample];
}

export const INDUSTRY_STORIES: Record<string, IndustryStory> = {
	'auto-repair': {
		image: '/images/solutions/workshop-car.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_auto_repair_1_prompt,
				title: m.website_story_auto_repair_1_title,
				detail: m.website_story_auto_repair_1_detail
			},
			{
				variant: 'ready',
				prompt: m.website_story_auto_repair_2_prompt,
				title: m.website_story_auto_repair_2_title,
				detail: m.website_story_auto_repair_2_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_auto_repair_3_prompt,
				title: m.website_story_auto_repair_3_title,
				detail: m.website_story_auto_repair_3_detail
			},
			{
				variant: 'reminder',
				prompt: m.website_story_auto_repair_4_prompt,
				title: m.website_story_auto_repair_4_title,
				detail: m.website_story_auto_repair_4_detail
			}
		]
	},
	beauty: {
		image: '/images/solutions/beauty.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_beauty_1_prompt,
				title: m.website_story_beauty_1_title,
				detail: m.website_story_beauty_1_detail
			},
			{
				variant: 'reminder',
				prompt: m.website_story_beauty_2_prompt,
				title: m.website_story_beauty_2_title,
				detail: m.website_story_beauty_2_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_beauty_3_prompt,
				title: m.website_story_beauty_3_title,
				detail: m.website_story_beauty_3_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_beauty_4_prompt,
				title: m.website_story_beauty_4_title,
				detail: m.website_story_beauty_4_detail
			}
		]
	},
	clinics: {
		image: '/images/solutions/clinics.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_clinics_1_prompt,
				title: m.website_story_clinics_1_title,
				detail: m.website_story_clinics_1_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_clinics_2_prompt,
				title: m.website_story_clinics_2_title,
				detail: m.website_story_clinics_2_detail
			},
			{
				variant: 'reminder',
				prompt: m.website_story_clinics_3_prompt,
				title: m.website_story_clinics_3_title,
				detail: m.website_story_clinics_3_detail
			},
			{
				variant: 'request',
				prompt: m.website_story_clinics_4_prompt,
				title: m.website_story_clinics_4_title,
				detail: m.website_story_clinics_4_detail
			}
		]
	},
	'auto-dealers': {
		image: '/images/solutions/workshop-car.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_auto_dealers_1_prompt,
				title: m.website_story_auto_dealers_1_title,
				detail: m.website_story_auto_dealers_1_detail
			},
			{
				variant: 'request',
				prompt: m.website_story_auto_dealers_2_prompt,
				title: m.website_story_auto_dealers_2_title,
				detail: m.website_story_auto_dealers_2_detail
			},
			{
				variant: 'reminder',
				prompt: m.website_story_auto_dealers_3_prompt,
				title: m.website_story_auto_dealers_3_title,
				detail: m.website_story_auto_dealers_3_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_auto_dealers_4_prompt,
				title: m.website_story_auto_dealers_4_title,
				detail: m.website_story_auto_dealers_4_detail
			}
		]
	},
	hotels: {
		image: '/images/solutions/hotels.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_hotels_1_prompt,
				title: m.website_story_hotels_1_title,
				detail: m.website_story_hotels_1_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_hotels_2_prompt,
				title: m.website_story_hotels_2_title,
				detail: m.website_story_hotels_2_detail
			},
			{
				variant: 'reminder',
				prompt: m.website_story_hotels_3_prompt,
				title: m.website_story_hotels_3_title,
				detail: m.website_story_hotels_3_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_hotels_4_prompt,
				title: m.website_story_hotels_4_title,
				detail: m.website_story_hotels_4_detail
			}
		]
	},
	restaurants: {
		image: '/images/solutions/restaurants.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_restaurants_1_prompt,
				title: m.website_story_restaurants_1_title,
				detail: m.website_story_restaurants_1_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_restaurants_2_prompt,
				title: m.website_story_restaurants_2_title,
				detail: m.website_story_restaurants_2_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_restaurants_3_prompt,
				title: m.website_story_restaurants_3_title,
				detail: m.website_story_restaurants_3_detail
			},
			{
				variant: 'request',
				prompt: m.website_story_restaurants_4_prompt,
				title: m.website_story_restaurants_4_title,
				detail: m.website_story_restaurants_4_detail
			}
		]
	},
	education: {
		image: '/images/solutions/education.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_education_1_prompt,
				title: m.website_story_education_1_title,
				detail: m.website_story_education_1_detail
			},
			{
				variant: 'reminder',
				prompt: m.website_story_education_2_prompt,
				title: m.website_story_education_2_title,
				detail: m.website_story_education_2_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_education_3_prompt,
				title: m.website_story_education_3_title,
				detail: m.website_story_education_3_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_education_4_prompt,
				title: m.website_story_education_4_title,
				detail: m.website_story_education_4_detail
			}
		]
	},
	'real-estate': {
		image: '/images/solutions/real-estate.webp',
		examples: [
			{
				variant: 'request',
				prompt: m.website_story_real_estate_1_prompt,
				title: m.website_story_real_estate_1_title,
				detail: m.website_story_real_estate_1_detail
			},
			{
				variant: 'question',
				prompt: m.website_story_real_estate_2_prompt,
				title: m.website_story_real_estate_2_title,
				detail: m.website_story_real_estate_2_detail
			},
			{
				variant: 'request',
				prompt: m.website_story_real_estate_3_prompt,
				title: m.website_story_real_estate_3_title,
				detail: m.website_story_real_estate_3_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_real_estate_4_prompt,
				title: m.website_story_real_estate_4_title,
				detail: m.website_story_real_estate_4_detail
			}
		]
	},
	ecommerce: {
		image: '/images/solutions/ecommerce.webp',
		examples: [
			{
				variant: 'question',
				prompt: m.website_story_ecommerce_1_prompt,
				title: m.website_story_ecommerce_1_title,
				detail: m.website_story_ecommerce_1_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_ecommerce_2_prompt,
				title: m.website_story_ecommerce_2_title,
				detail: m.website_story_ecommerce_2_detail
			},
			{
				variant: 'request',
				prompt: m.website_story_ecommerce_3_prompt,
				title: m.website_story_ecommerce_3_title,
				detail: m.website_story_ecommerce_3_detail
			},
			{
				variant: 'outbound',
				prompt: m.website_story_ecommerce_4_prompt,
				title: m.website_story_ecommerce_4_title,
				detail: m.website_story_ecommerce_4_detail
			}
		]
	}
};
