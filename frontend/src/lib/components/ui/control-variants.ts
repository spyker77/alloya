import { tv, type VariantProps } from 'tailwind-variants';

export const inputVariants = tv({
	base: 'border-input bg-background ring-offset-background placeholder:text-muted-foreground flex w-full touch-manipulation rounded-lg border px-3 py-2.5 text-base focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm',
	variants: {
		size: {
			default: 'h-11',
			textarea: 'min-h-[100px]'
		},
		invalid: {
			true: 'border-destructive focus-visible:ring-destructive'
		}
	},
	defaultVariants: {
		size: 'default'
	}
});

export type InputVariantProps = VariantProps<typeof inputVariants>;
