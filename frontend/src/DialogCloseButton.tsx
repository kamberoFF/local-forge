import type { JSX } from '@solidjs/web';

type Props = Pick<JSX.ButtonHTMLAttributes<HTMLButtonElement>, 'ref' | 'autofocus'> & {
  label?: string;
  onClick: () => void;
};

export default function DialogCloseButton(props: Props) {
  return (
    <button
      ref={props.ref}
      type="button"
      autofocus={props.autofocus}
      aria-label={props.label ?? 'Close'}
      class="grid size-11 shrink-0 place-items-center rounded-lg text-muted hover:bg-subtle hover:text-ink"
      onClick={() => props.onClick()}
    >
      <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">
        <path d="m6 6 12 12M18 6 6 18" />
      </svg>
    </button>
  );
}
