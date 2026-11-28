import { createUniqueId, Match, Show, Switch } from 'solid-js';

import type { DocumentPageReference, PageRange } from './api';
import { useSourcePreview } from './source-preview';

export default function SourcePreview(props: {
  page: DocumentPageReference;
  range?: PageRange;
  focusHeading: () => void;
}) {
  const preview = useSourcePreview(() => ({ page: props.page, range: props.range }));
  const descriptionId = createUniqueId();
  const textHeadingId = createUniqueId();

  return (
    <>
      <p role="status" class="text-sm text-slate-700 empty:sr-only">
        <Switch>
          <Match when={preview.kind() === 'loading' || (preview.image() && !preview.decoded())}>Loading page preview…</Match>
          <Match when={preview.image()?.highlightUnavailable}>Highlight unavailable.</Match>
        </Switch>
      </p>
      <Show when={preview.image()} keyed>
        {(current) => (
          <img
            class="mx-auto h-auto max-w-full rounded-md border border-slate-200 bg-white shadow-sm"
            src={current.src}
            alt={`Original PDF page ${props.page.pageNumber}`}
            aria-describedby={preview.description() ? descriptionId : undefined}
            onLoad={preview.decode}
            onError={preview.failDecode}
          />
        )}
      </Show>
      <Show when={preview.kind() === 'missing'}>
        <p role="alert" class="text-sm text-red-700">Source unavailable.</p>
      </Show>
      <Show when={preview.kind() === 'failed'}>
        <p role="alert" class="text-sm text-red-700">Page preview unavailable.</p>
        <button type="button" class="rounded-md border border-slate-300 bg-white px-3 py-2 text-sm font-medium" onClick={() => {
          props.focusHeading();
          preview.retry();
        }}>
          Retry preview
        </button>
      </Show>
      <Show when={preview.kind() !== 'missing'}>
        <p id={descriptionId} hidden>{preview.description()}</p>
        <Show when={preview.decoded() || preview.kind() === 'failed'}>
          <p role="status" class="text-sm text-slate-700 empty:sr-only">
            <Switch>
              <Match when={preview.textKind() === 'loading'}>Loading page text…</Match>
              <Match when={preview.textKind() === 'unavailable'}>Page text unavailable.</Match>
            </Switch>
          </p>
          <Show when={preview.text()} keyed>
            {(current) => (
              <section class="rounded-md border border-slate-200 bg-white p-4" aria-labelledby={textHeadingId}>
                <h3 id={textHeadingId} class="font-semibold">Extracted text</h3>
                <pre class="mt-3 font-sans leading-relaxed wrap-break-word whitespace-pre-wrap">
                  <Show when={preview.passage()} keyed fallback={current.text}>
                    {(parts) => <>{parts.before}<mark class="bg-amber-200 text-slate-950">{parts.passage}</mark>{parts.after}</>}
                  </Show>
                </pre>
              </section>
            )}
          </Show>
        </Show>
      </Show>
    </>
  );
}
