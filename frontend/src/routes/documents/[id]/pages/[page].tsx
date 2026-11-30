import { Title } from '@solidjs/meta';
import { useLocation } from '@solidjs/router';
import type { RouteProps } from '@solidjs/router';
import { createMemo, onSettled, Show } from 'solid-js';

import SourcePreview from '../../../../features/documents/SourcePreview';
import { isDocumentId, parseDocumentPage, parsePageRange } from '../../../../features/documents/api';
import type { PageRange } from '../../../../features/documents/api';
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
  const returnHref = createMemo(() => {
    const context = new URLSearchParams(location.hash.slice(1));
    const chat = context.get('chat');
    const citation = context.get('citation');
    if (chat && isDocumentId(chat) && citation?.startsWith('citation-')) {
      return `${paths.ask()}?${new URLSearchParams({ chat })}#${encodeURIComponent(citation)}`;
    }
    return `${paths.ask()}#conversation-transcript`;
  });
  let heading: HTMLHeadingElement | undefined;
  const focusHeading = () => heading?.focus();
  onSettled(() => { focusHeading(); });

  return (
    <main class="min-h-full bg-canvas px-4 py-6 text-ink sm:py-10">
      <Title>{`${title()} | Local Forge`}</Title>
      <div class="mx-auto max-w-5xl space-y-4">
        <h1 ref={heading} tabindex="-1" class="text-3xl font-bold tracking-tight">{title()}</h1>
        <a
          class="inline-flex min-h-9 items-center text-sm font-medium text-accent underline underline-offset-2 hover:text-accent-hover pointer-coarse:min-h-11"
          href={returnHref()}
          rel="external"
        >Back to conversation</a>
        <Show when={source()} keyed fallback={<p role="alert" class="rounded-md bg-danger-soft px-3 py-2 text-sm text-danger">Source unavailable.</p>}>
          {(current) => <SourcePreview page={current.page} range={current.range} focusHeading={focusHeading} />}
        </Show>
      </div>
    </main>
  );
}
