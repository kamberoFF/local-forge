import { createUniqueId, Match, Show, Switch } from 'solid-js';

import type { DocumentPageReference, PageRange } from './api';
import { useSourcePreview } from './source-preview';

export default function SourcePreview(props: {
  page: DocumentPageReference;
  range?: PageRange;
  focusHeading: () => void;
  comparison?: boolean;
}) {
  const preview = useSourcePreview(() => ({ page: props.page, range: props.range }));
  const descriptionId = createUniqueId();
  const textHeadingId = createUniqueId();

  return (
    <div class={props.comparison ? 'grid items-start gap-4 @min-[760px]:grid-cols-2 @min-[760px]:gap-6' : 'space-y-4'}>
      <div class="min-w-0 space-y-3">
        <Show when={props.comparison}><h2 class="font-semibold">Original page</h2></Show>
        <p role="status" class="text-sm text-muted empty:sr-only">
          <Switch>
            <Match when={preview.kind() === 'loading' || (preview.image() && !preview.decoded())}>Loading page preview…</Match>
            <Match when={preview.image()?.highlightUnavailable}>Highlight unavailable.</Match>
          </Switch>
        </p>
        <Show when={preview.image()} keyed>
          {(current) => (
            <img
              class="mx-auto h-auto max-w-full rounded-sm border border-line bg-canvas"
              src={current.src}
              alt={`Original PDF page ${props.page.pageNumber}`}
              aria-describedby={preview.description() ? descriptionId : undefined}
              onLoad={preview.decode}
              onError={preview.failDecode}
            />
          )}
        </Show>
        <Show when={preview.kind() === 'missing'}>
          <p role="alert" class="rounded-md bg-danger-soft px-3 py-2 text-sm text-danger">Source unavailable.</p>
        </Show>
        <Show when={preview.kind() === 'failed'}>
          <p role="alert" class="rounded-md bg-danger-soft px-3 py-2 text-sm text-danger">Page preview unavailable.</p>
          <button type="button" class="min-h-9 rounded-lg border border-control bg-panel px-3 py-1.5 text-sm font-medium hover:bg-subtle pointer-coarse:min-h-11" onClick={() => {
            props.focusHeading();
            preview.retry();
          }}>
            Retry preview
          </button>
        </Show>
      </div>
      <div class="min-w-0 space-y-3">
        <Show when={preview.kind() !== 'missing'}>
          <p id={descriptionId} hidden>{preview.description()}</p>
          <Show when={preview.decoded() || preview.kind() === 'failed'}>
            <p role="status" class="text-sm text-muted empty:sr-only">
              <Switch>
                <Match when={preview.textKind() === 'loading'}>Loading page text…</Match>
                <Match when={preview.textKind() === 'unavailable'}>Page text unavailable.</Match>
              </Switch>
            </p>
            <Show when={preview.text()} keyed>
              {(current) => (
                <section class="rounded-sm border border-line bg-canvas p-4 sm:p-5" aria-labelledby={textHeadingId}>
                  <Show when={props.comparison} fallback={<h3 id={textHeadingId} class="font-semibold">Extracted text</h3>}>
                    <h2 id={textHeadingId} class="font-semibold">Extracted text</h2>
                  </Show>
                  <pre class="mt-3 font-sans leading-relaxed wrap-anywhere whitespace-pre-wrap">
                    <Show when={preview.passage()} keyed fallback={current.text}>
                      {(parts) => <>{parts.before}<mark class="box-decoration-clone bg-highlight px-0.5 text-ink">{parts.passage}</mark>{parts.after}</>}
                    </Show>
                  </pre>
                </section>
              )}
            </Show>
          </Show>
        </Show>
      </div>
    </div>
  );
}
