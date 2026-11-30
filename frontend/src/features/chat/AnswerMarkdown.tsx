import MarkdownIt from 'markdown-it';

import './answer-markdown.css';

const markdown = new MarkdownIt({ html: false, breaks: true });

// Show image descriptions without making automatic requests to model-supplied URLs.
markdown.renderer.rules.image = (tokens, index, options, env, renderer) =>
  markdown.utils.escapeHtml(renderer.renderInlineAsText(tokens[index]?.children ?? [], options, env));

export default function AnswerMarkdown(props: { text: string }) {
  return (
    // markdown-it escapes raw HTML and validates link destinations in this configuration.
    // oxlint-disable-next-line solid/no-innerhtml
    <div class="answer-markdown wrap-anywhere leading-relaxed" innerHTML={markdown.render(props.text)} />
  );
}
