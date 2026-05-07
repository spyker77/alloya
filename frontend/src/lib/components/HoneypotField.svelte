<script lang="ts">
	// `name` must stay in sync with backend BotTrapFields.fax_number.
	interface Props {
		id: string;
		value: string;
	}
	let { id, value = $bindable() }: Props = $props();
</script>

<div class="absolute h-0 w-0 overflow-hidden" aria-hidden="true">
	<label for={id}>Fax number</label>
	<input {id} type="text" name="fax_number" bind:value tabindex={-1} autocomplete="off" />
</div>
