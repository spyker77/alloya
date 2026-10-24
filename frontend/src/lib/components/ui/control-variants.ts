import { variants, type VariantProps } from '#lib/components/ui/variants.js';

export const inputVariants = variants({
	base: 'border-input bg-background ring-offset-background placeholder:text-muted-foreground flex w-full touch-manipulation border px-4 py-2.5 text-base focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm',
	variants: {
		size: {
			default: 'h-11',
			textarea: 'min-h-[100px]'
		},
		shape: {
			pill: 'rounded-full',
			rect: 'rounded-lg',
			bare: 'rounded-none border-0 bg-transparent px-0 shadow-none'
		},
		invalid: {
			true: 'border-destructive focus-visible:ring-destructive'
		}
	},
	defaultVariants: {
		size: 'default',
		shape: 'pill'
	}
});

export type InputVariantProps = VariantProps<typeof inputVariants>;
