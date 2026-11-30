import MarkdownIt from 'markdown-it';
import { createEffect } from 'solid-js';

import { useCopyFeedback } from './copy-feedback';
import './answer-markdown.css';

const markdown = new MarkdownIt({ html: false, breaks: true });

// Show image descriptions without making automatic requests to model-supplied URLs.
markdown.renderer.rules.image = (tokens, index, options, env, renderer) =>
  markdown.utils.escapeHtml(renderer.renderInlineAsText(tokens[index]?.children ?? [], options, env));

const renderFence = markdown.renderer.rules.fence;
markdown.renderer.rules.fence = (tokens, index, options, env, renderer) => {
  const token = tokens[index];
  const label = markdown.utils.escapeHtml(token?.info.trim().split(/\s+/)[0] || 'Code');
  const id = token?.map?.[0] ?? index;
  return `<div class="answer-code"><div class="answer-code-bar"><span>${label}</span><button type="button" data-copy-code="${id}">Copy code</button></div>${renderFence?.(tokens, index, options, env, renderer) ?? ''}</div>\n`;
};
markdown.renderer.rules.table_open = (tokens, index, options, _env, renderer) =>
  `<div class="answer-table">${renderer.renderToken(tokens, index, options)}`;
markdown.renderer.rules.table_close = (tokens, index, options, _env, renderer) =>
  `${renderer.renderToken(tokens, index, options)}</div>\n`;

export default function AnswerMarkdown(props: { text: string }) {
  const clipboard = useCopyFeedback('Code');
  let content: HTMLDivElement | undefined;

  createEffect(() => markdown.render(props.text), (html) => {
    if (!content) return;
    const focused = document.activeElement;
    const linkIndex = focused instanceof HTMLAnchorElement && content.contains(focused)
      ? Array.from(content.querySelectorAll('a')).indexOf(focused) : -1;
    const codeId = focused instanceof HTMLButtonElement && content.contains(focused)
      ? focused.dataset.copyCode : undefined;

    // markdown-it escapes raw HTML and validates link destinations in this configuration.
    // oxlint-disable-next-line solid/no-innerhtml
    content.innerHTML = html;
    if (codeId !== undefined) content.querySelector<HTMLButtonElement>(`[data-copy-code="${codeId}"]`)?.focus({ preventScroll: true });
    if (linkIndex !== -1 && focused instanceof HTMLAnchorElement) {
      const next = content.querySelectorAll('a')[linkIndex];
      if (next?.href === focused.href) next.focus({ preventScroll: true });
    }
  });

  return (
    <>
      <div ref={content} class="answer-markdown" onClick={(event) => {
        const target = event.target;
        if (!(target instanceof HTMLButtonElement) || target.dataset.copyCode === undefined) return;
        const code = target.closest('.answer-code')?.querySelector('pre code')?.textContent;
        if (code !== undefined && code !== null) void clipboard.copy(code);
      }} />
      <p role="status" class="mt-1 text-xs text-muted empty:sr-only">{clipboard.feedback()}</p>
    </>
  );
}
