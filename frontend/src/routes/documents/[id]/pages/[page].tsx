import { Title } from '@solidjs/meta';
import { useLocation } from '@solidjs/router';
import type { RouteProps } from '@solidjs/router';
import { createMemo, onSettled, Show } from 'solid-js';

import SourcePreview from '../../../../features/documents/SourcePreview';
import { isDocumentId, parseDocumentPage, parsePageRange } from '../../../../features/documents/api';
import type { PageRange } from '../../../../features/documents/api';
import { previewReturnTarget } from '../../../../features/documents/preview-navigation';
import { paths } from '../../../../router';

const rangeOffset = /^[0-9]{1,16}$/;

function parseRange(search: string): PageRange | undefined {
  const query = new URLSearchParams(search);
  const [startValue, extraStart] = query.getAll('start');
  const [endValue, extraEnd] = query.getAll('end');
  if (extraStart !== undefined || extraEnd !== undefined ||
    startValue === undefined || endValue === undefined ||
    !rangeOffset.test(startValue) || !rangeOffset.test(endValue)) return;
  return parsePageRange(Number(startValue), Number(endValue));
}

export default function PagePreview(props: RouteProps<'/documents/:id/pages/:page'>) {
  const location = useLocation();
  const source = createMemo(() => {
    const page = parseDocumentPage(
      props.params.id,
      /^\d+$/.test(props.params.page) ? Number(props.params.page) : undefined,
    );
    if (page) return { page, range: parseRange(location.search) };
  });
  const title = () => {
    const current = source();
    return current ? `Page ${current.page.pageNumber}` : 'Page preview';
  };
  const returnTarget = createMemo(() => previewReturnTarget(
    location.hash, isDocumentId(props.params.id) ? props.params.id : undefined,
  ));
  const fullPdfHref = () => {
    const current = source();
    if (current) return `${paths.documents(current.page.documentId)}?page=${current.page.pageNumber}${location.hash}`;
  };
  let heading: HTMLHeadingElement | undefined;
  const focusHeading = () => heading?.focus();
  onSettled(() => { focusHeading(); });

  return (
    <main class="min-h-full bg-canvas px-4 py-6 text-ink sm:py-10">
      <Title>{`${title()} | Local Forge`}</Title>
      <div class="@container mx-auto max-w-[90rem] space-y-4">
        <h1 ref={heading} tabindex="-1" class="text-3xl font-bold tracking-tight">{title()}</h1>
        <div class="flex flex-wrap gap-x-5 gap-y-1">
          <a class="inline-flex min-h-9 items-center gap-1.5 text-sm font-semibold text-accent hover:underline pointer-coarse:min-h-11"
            href={returnTarget().href} rel={returnTarget().external ? 'external' : undefined}>
            <span aria-hidden="true">←</span> {returnTarget().label}
          </a>
          <Show when={fullPdfHref()}>
            {(href) => <a class="inline-flex min-h-9 items-center text-sm font-semibold text-accent hover:underline pointer-coarse:min-h-11"
              href={href()}>Open full PDF</a>}
          </Show>
        </div>
        <Show when={source()} keyed fallback={<p role="alert" class="rounded-md bg-danger-soft px-3 py-2 text-sm text-danger">Source unavailable.</p>}>
          {(current) => <SourcePreview page={current.page} range={current.range} comparison focusHeading={focusHeading} />}
        </Show>
      </div>
    </main>
  );
}
