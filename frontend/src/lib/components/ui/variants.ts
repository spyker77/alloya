import { cn } from '#lib/utils/index.js';

type VariantOptions = Record<string, string>;

export function variants<V extends Record<string, VariantOptions>>(config: {
	base: string;
	variants: V;
	defaultVariants?: { [K in keyof V]?: keyof V[K] & string };
}) {
	const keys = Object.keys(config.variants) as Array<keyof V & string>;
	const resolve = (props: { [K in keyof V]?: (keyof V[K] & string) | boolean | null } = {}) =>
		cn(
			config.base,
			...keys.map((key) => {
				const chosen = props[key] ?? config.defaultVariants?.[key];
				return chosen === undefined || chosen === false ? undefined : config.variants[key][String(chosen)];
			})
		);
	return Object.assign(resolve, { variants: config.variants });
}

export type VariantProps<F> = F extends (props?: infer P) => string ? NonNullable<P> : never;
