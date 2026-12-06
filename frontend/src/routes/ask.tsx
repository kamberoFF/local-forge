import { Title } from '@solidjs/meta';
import { useLocation, useNavigate } from '@solidjs/router';
import { createEffect, createMemo, createSignal, createUniqueId, For, Match, onSettled, Show, Switch } from 'solid-js';

import AnswerMarkdown from '../features/chat/AnswerMarkdown';
import { useChat } from '../features/chat/chat-context';
import { generationMessages, outcomeMessages } from '../features/chat/chat-feedback';
import { useCopyFeedback } from '../features/chat/copy-feedback';
import { turnScope } from '../features/chat/history';
import type { ChatTurn } from '../features/chat/history';
import { buttonClass } from '../features/chat/WorkspaceShell';
import DocumentScopePicker from '../features/documents/DocumentScopePicker';
import SourcePreview from '../features/documents/SourcePreview';
import { useDocumentWorkspace } from '../features/documents/document-workspace';
import { scopeFilenames, scopeLabel } from '../features/documents/document-scope';
import type { DocumentScope } from '../features/documents/document-scope';
import { getLibraryReadiness, parseDocumentPage, parsePageRange } from '../features/documents/api';
import type { DocumentPageReference, LibraryReadiness, PageRange } from '../features/documents/api';
import { paths } from '../router';

const dialogueClass = 'mx-auto w-full max-w-[44rem]';
const linkClass = 'font-medium text-accent underline underline-offset-2 hover:text-accent-hover';
const composerControlClass = 'min-h-9 rounded-lg border border-line bg-canvas px-2.5 text-sm font-medium text-ink hover:bg-subtle disabled:opacity-50 pointer-coarse:min-h-11';
const sendButtonClass = 'inline-flex min-h-11 min-w-11 items-center justify-center gap-2 rounded-xl bg-accent px-3 text-sm font-semibold text-on-accent hover:bg-accent-hover disabled:bg-subtle disabled:text-muted';
const sourceRegionId = 'citation-preview';

const readinessMessages = {
  empty: 'Upload a PDF to ask questions.',
  preparing: 'PDFs are being prepared for search.',
  needs_attention: 'Your PDFs need attention before they can answer questions.',
  ready: 'Your PDFs are ready for questions.',
} satisfies Record<LibraryReadiness, string>;

type ReadinessCheck =
  | { kind: 'checking' }
  | { kind: 'current'; status: LibraryReadiness }
  | { kind: 'unavailable'; lastKnown?: LibraryReadiness };

function useReadiness() {
  const [readiness, setReadiness] = createSignal<ReadinessCheck>({ kind: 'checking' });
  const [checking, setChecking] = createSignal(false);
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lastKnown: LibraryReadiness | undefined;

  async function check() {
    const { signal } = controller;
    if (checking() || signal.aborted) return;
    clearTimeout(timer);
    setChecking(true);
    try {
      const status = await getLibraryReadiness(signal);
      if (signal.aborted) return;
      lastKnown = status;
      setReadiness({ kind: 'current', status });
      timer = setTimeout(() => void check(), status === 'preparing' ? 1500 : 5000);
    } catch {
      if (!signal.aborted) setReadiness({ kind: 'unavailable', lastKnown });
    } finally {
      if (!signal.aborted) setChecking(false);
    }
  }

  onSettled(() => {
    void check();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  });

  const current = () => {
    const state = readiness();
    return state.kind === 'current' ? state.status : undefined;
  };
  const stale = () => {
    const state = readiness();
    return state.kind === 'unavailable' ? state.lastKnown : undefined;
  };

  return { readiness, checking, check, current, stale };
}

function Readiness(props: { status: ReturnType<typeof useReadiness> }) {
  const workspace = useDocumentWorkspace();
  return (
    <div id="library-readiness" class="flex flex-wrap gap-x-2 text-xs text-muted" aria-live="polite">
      <Switch>
        <Match when={props.status.readiness().kind === 'checking'}>
          <p>Checking search readiness…</p>
        </Match>
        <Match when={props.status.current()}>
          {(status) => (
            <>
              <p class={status() === 'ready' ? 'sr-only' : undefined}>{readinessMessages[status()]}</p>
              <Show when={status() === 'empty'}>
                <button type="button" class={linkClass} aria-haspopup="dialog" onClick={() => workspace.openUpload()}>
                  Upload a PDF
                </button>
              </Show>
              <Show when={status() === 'preparing' || status() === 'needs_attention'}>
                <a class={linkClass} href={paths()}>Open Documents</a>
              </Show>
            </>
          )}
        </Match>
        <Match when={props.status.readiness().kind === 'unavailable'}>
          <p>Could not check search readiness.</p>
          <Show when={props.status.stale()}>
            {(status) => <><p>Last known readiness is stale.</p><p>{readinessMessages[status()]}</p></>}
          </Show>
          <button
            type="button"
            class={`${linkClass} disabled:opacity-50`}
            disabled={props.status.checking()}
            onClick={() => void props.status.check()}
          >
            {props.status.checking() ? 'Checking…' : 'Retry readiness check'}
          </button>
        </Match>
      </Switch>
    </div>
  );
}

type CitationSource = {
  page: DocumentPageReference;
  range: PageRange;
  filename: string;
  href: string;
};

function CitationPreview(props: { source: CitationSource; newTabHref: string; close: () => void }) {
  const headingId = createUniqueId();
  let heading: HTMLHeadingElement | undefined;
  const focusHeading = () => heading?.focus();
  onSettled(() => { focusHeading(); });

  return (
    <section
      id={sourceRegionId}
      aria-labelledby={headingId}
      class="min-h-0 min-w-0 flex-1 space-y-4 overflow-y-auto overscroll-contain bg-panel p-4 sm:p-5 lg:min-w-64 lg:max-w-xl lg:flex-none lg:basis-[34%] lg:border-l lg:border-line"
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          props.close();
        }
      }}
    >
      <header class="space-y-2">
        <div class="flex items-center justify-between gap-2">
          <button
            type="button"
            class="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-2 text-sm font-medium text-accent hover:bg-subtle active:bg-subtle lg:min-h-9 pointer-coarse:min-h-11"
            onClick={() => props.close()}
          >
            <svg aria-hidden="true" class="size-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M19 12H5m7-7-7 7 7 7" />
            </svg>
            Back to answer
          </button>
          <p class="text-right text-sm font-medium text-muted">PDF source</p>
        </div>
        <h2 ref={heading} id={headingId} tabindex="-1" class="text-xl font-semibold wrap-anywhere">
          {props.source.filename} · Page {props.source.page.pageNumber}
        </h2>
        <a class={`${linkClass} inline-flex min-h-9 items-center text-sm pointer-coarse:min-h-11`}
          href={props.newTabHref} target="_blank" rel="noopener">Open in new tab</a>
      </header>
      <SourcePreview page={props.source.page} range={props.source.range} focusHeading={focusHeading} />
    </section>
  );
}

function Turn(props: {
  turn: ChatTurn;
  canRetry: boolean;
  focusComposer: () => void;
  refreshScope: (trigger: HTMLButtonElement) => void;
  openSource: (source: CitationSource, trigger: HTMLAnchorElement) => void;
  expandedCitation?: string;
}) {
  const chat = useChat();
  const clipboard = useCopyFeedback('Answer Markdown');
  const outcome = () => props.turn.outcome === 'pending' && chat.active()?.id !== props.turn.attemptId
    ? 'interrupted'
    : props.turn.outcome;
  const retryable = () => ['stopped', 'failed', 'interrupted', 'unavailable', 'scope_unavailable'].includes(outcome());
  const outcomeMessage = () => {
    const value = outcome();
    return value === 'pending' ? '' : outcomeMessages[value];
  };
  const citationNumbers = createMemo(() => {
    const numbers = new Map<string, number>();
    for (const { citations } of props.turn.paragraphs) {
      for (const { chunkId } of citations) {
        if (!numbers.has(chunkId)) numbers.set(chunkId, numbers.size + 1);
      }
    }
    return numbers;
  });

  return (
    <article class="min-w-0 space-y-3 border-t border-line pt-5 first:border-0 first:pt-0" aria-labelledby={`question-${props.turn.id}`}>
      <h2 id={`question-${props.turn.id}`} class="ml-auto w-fit max-w-[92%] rounded-xl rounded-br-sm bg-subtle px-3.5 py-2.5 font-medium wrap-anywhere whitespace-pre-wrap">
        {props.turn.question}
      </h2>
      <Show when={chat.mode() === 'pdfs'}>
        <p class="ml-auto max-w-full text-right text-xs text-muted wrap-anywhere">
          PDF scope · {scopeFilenames(turnScope(props.turn)) || scopeLabel(turnScope(props.turn))}
        </p>
      </Show>
      <Show when={props.turn.paragraphs.length}>
        <section aria-label="Answer" class="min-w-0 space-y-3 pt-1">
          <For each={props.turn.paragraphs} keyed={false}>
            {(paragraph, paragraphIndex) => (
              <div>
                <AnswerMarkdown text={paragraph().text} />
                <Show when={paragraph().citations.length}>
                  <ul class="mt-2 flex flex-wrap gap-2" aria-label="Sources">
                    <For each={paragraph().citations}>
                      {(citation, citationIndex) => {
                        const number = () => citationNumbers().get(citation.chunkId);
                        const page = parseDocumentPage(citation.documentId, citation.pageNumber);
                        const range = parsePageRange(citation.displayRange.start, citation.displayRange.end);
                        if (!page || !range) return null;
                        const filename = citation.filename || 'Uploaded PDF';
                        const href = `${paths.documents(page.documentId).pages(page.pageNumber)}?start=${range.start}&end=${range.end}`;
                        const id = () => `citation-${props.turn.id}-${paragraphIndex}-${citationIndex()}`;
                        const expanded = () => props.expandedCitation === id();
                        return (
                          <li>
                            <a
                              id={id()}
                              href={href}
                              aria-label={`[${number()}] ${filename} · Page ${page.pageNumber}`}
                              aria-expanded={expanded() ? 'true' : 'false'}
                              aria-controls={expanded() ? sourceRegionId : undefined}
                              class="inline-grid min-h-7 min-w-7 place-items-center rounded-md border border-control bg-selected px-1.5 text-sm font-semibold text-accent hover:bg-subtle pointer-coarse:min-h-11 pointer-coarse:min-w-11"
                              onClick={(event) => {
                                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                                event.preventDefault();
                                props.openSource({ page, range, filename, href }, event.currentTarget);
                              }}
                            >
                              [{number()}]
                            </a>
                          </li>
                        );
                      }}
                    </For>
                  </ul>
                </Show>
              </div>
            )}
          </For>
          <div class="flex flex-wrap items-center gap-x-2">
            <button
              type="button"
              class="inline-flex min-h-9 items-center gap-1.5 rounded-md px-2 text-xs font-semibold text-muted hover:bg-subtle hover:text-ink pointer-coarse:min-h-11"
              aria-label="Copy answer Markdown"
              onClick={() => void clipboard.copy(props.turn.paragraphs.map(({ text }) => text).join('\n\n'))}
            >
              <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                <rect x="8" y="8" width="12" height="12" rx="2" />
                <path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2" />
              </svg>
              Copy
            </button>
            <span role="status" class="text-xs text-muted empty:sr-only">{clipboard.feedback()}</span>
          </div>
        </section>
      </Show>
      <div role="status" class={['flex items-center gap-2 text-sm text-muted empty:sr-only', {
        'sr-only': outcome() === 'answered' && props.turn.paragraphs.length > 0,
      }]}>
        <Switch>
          <Match when={outcome() === 'pending'}>
            <progress aria-label={generationMessages[chat.stage()]} class="inline-block w-12 shrink-0 accent-accent" />
            {generationMessages[chat.stage()]}
          </Match>
          <Match when={!retryable() || outcome() === 'stopped'}>
            {outcomeMessage()}
          </Match>
        </Switch>
      </div>
      <Show when={outcome() === 'insufficient'}>
        <button type="button" class={buttonClass} onClick={() => {
          chat.newChat('general');
          props.focusComposer();
        }}>Start General chat</button>
      </Show>
      <Show when={retryable() && outcome() !== 'stopped'}>
        <p role="alert" class="w-fit rounded-md bg-danger-soft px-2.5 py-1 text-sm text-danger">
          {outcomeMessage()}
        </p>
      </Show>
      <div class="flex flex-wrap gap-2 empty:hidden">
        <Show when={outcome() === 'scope_unavailable'}>
          <button type="button" class={buttonClass} aria-haspopup="dialog" onClick={(event) => props.refreshScope(event.currentTarget)}>
            Refresh library and choose PDFs
          </button>
        </Show>
        <Show when={retryable()}>
          <button type="button" class={buttonClass} disabled={!props.canRetry} onClick={() => {
            chat.retry(props.turn);
            props.focusComposer();
          }}>
            Retry
          </button>
        </Show>
      </div>
    </article>
  );
}

const welcomeContent = {
  pdfs: {
    title: 'What’s in your PDFs?',
    description: 'Ask about the PDFs in your scope and follow citations back to the source.',
    prompts: ['Summarize the main points', 'Find key dates and deadlines', 'List the open questions'],
  },
  general: {
    title: 'What can I help with?',
    description: 'Use General chat to write, brainstorm, and work through ideas.',
    prompts: ['Help me draft an email', 'Explain a topic step by step', 'Brainstorm ideas for a project'],
  },
};

function ChatWelcome(props: { mode: keyof typeof welcomeContent; usePrompt: (prompt: string) => void }) {
  const content = () => welcomeContent[props.mode];
  return (
    <div class={`${dialogueClass} my-auto py-6 sm:py-9`}>
      <div class="mx-auto max-w-[34rem] space-y-3">
        <span class="grid size-11 place-items-center rounded-xl bg-selected text-accent" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
            <Show when={props.mode === 'pdfs'} fallback={<path d="M5 18l-2 2V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5Zm3-7h8m-8 3h5" />}>
              <path d="M8 3h7l4 4v14H5V3h3Zm6 0v5h5M8 12h8m-8 4h6" />
            </Show>
          </svg>
        </span>
        <h1 class="text-3xl font-semibold tracking-tight sm:text-4xl">{content().title}</h1>
        <p class="max-w-[30rem] text-sm leading-relaxed text-muted sm:text-base">{content().description}</p>
        <ul class="flex flex-wrap gap-2 pt-2">
          <For each={content().prompts}>{(prompt) => (
            <li>
              <button type="button" class={`${buttonClass} inline-flex items-center gap-2 text-left`} onClick={() => props.usePrompt(prompt)}>
                {prompt}
                <svg aria-hidden="true" class="size-3.5 shrink-0 text-muted" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M7 17 17 7M7 7h10v10" />
                </svg>
              </button>
            </li>
          )}</For>
        </ul>
      </div>
    </div>
  );
}

export default function Ask() {
  const chat = useChat();
  const location = useLocation();
  const navigate = useNavigate();
  const readiness = useReadiness();
  const [questionError, setQuestionError] = createSignal('');
  const [composing, setComposing] = createSignal(false);
  const [showJump, setShowJump] = createSignal(false);
  const [scopePicker, setScopePicker] = createSignal<{
    trigger: HTMLButtonElement;
    chatId: string | undefined;
    scope: DocumentScope;
  }>();
  const activeScopePicker = createMemo(() => {
    const picker = scopePicker();
    if (picker && picker.chatId === chat.selectedId() && chat.mode() === 'pdfs') return picker;
  });
  const [openCitation, setOpenCitation] = createSignal<{
    source: CitationSource;
    trigger: HTMLAnchorElement;
    chatId: string | undefined;
  }>();
  const activeCitation = createMemo(() => {
    const citation = openCitation();
    return citation?.chatId === chat.selectedId() ? citation : undefined;
  });
  const canAsk = (scope: DocumentScope) => !chat.loading() && !chat.active() &&
    (chat.mode() === 'general' || scope.kind === 'selected' || readiness.current() === 'ready');
  const canSend = () => canAsk(chat.composerScope()) && !composing() && !!chat.draftText().trim();
  const welcome = () => !chat.loading() && !chat.selected();
  const selectedAttempt = () => chat.active()?.chatId === chat.selectedId() && !!chat.active();
  let questionField: HTMLTextAreaElement | undefined;
  let transcript: HTMLDivElement | undefined;
  let followTranscript = true;
  let compositionEditor: string | undefined;

  function updateTranscriptFollow(element: HTMLDivElement) {
    followTranscript = element.scrollHeight - element.scrollTop - element.clientHeight < 48;
    setShowJump(!followTranscript);
  }

  function jumpToLatest() {
    followTranscript = true;
    setShowJump(false);
    if (transcript) transcript.scrollTop = transcript.scrollHeight;
  }

  function openScopePicker(trigger: HTMLButtonElement) {
    setScopePicker({ trigger, chatId: chat.selectedId(), scope: chat.composerScope() });
  }

  createEffect(
    () => {
      const anchor = location.hash.slice(1);
      if (anchor !== 'conversation-transcript' && !anchor.startsWith('citation-')) return;
      if (chat.loading()) return;
      const requested = new URLSearchParams(location.search).get('chat');
      const select = requested && requested !== chat.selectedId() && chat.chats().some(({ id }) => id === requested)
        ? requested
        : undefined;
      return { anchor, select };
    },
    (destination) => {
      if (!destination) return;
      const frame = requestAnimationFrame(() => {
        if (destination.select) {
          chat.select(destination.select);
          return;
        }
        const target = document.getElementById(destination.anchor);
        if (target && target !== transcript && transcript?.contains(target)) {
          target.focus();
          updateTranscriptFollow(transcript);
        } else transcript?.focus();
        void navigate(paths.ask(), { replace: true, scroll: false });
      });
      return () => cancelAnimationFrame(frame);
    },
  );

  createEffect(
    () => ({ id: chat.editorId(), turns: chat.selected()?.turns }),
    (next, previous) => {
      if (next.id !== previous?.id) jumpToLatest();
      const frame = requestAnimationFrame(() => {
        if (followTranscript && transcript) transcript.scrollTop = transcript.scrollHeight;
      });
      return () => cancelAnimationFrame(frame);
    },
  );

  createEffect(
    chat.editorId,
    () => {
      compositionEditor = undefined;
      setComposing(false);
      setQuestionError('');
      setOpenCitation(undefined);
      setScopePicker(undefined);
    },
  );

  createEffect(chat.draftText, (draft) => {
    if (questionField && compositionEditor === undefined && questionField.value !== draft) questionField.value = draft;
  });

  function closeCitation() {
    const citation = activeCitation();
    setOpenCitation(undefined);
    requestAnimationFrame(() => {
      if (activeCitation()) return;
      const trigger = citation?.trigger;
      if (trigger?.isConnected) trigger.focus();
      else questionField?.focus();
    });
  }

  function sendQuestion() {
    if (!canSend() || !questionField || compositionEditor !== undefined) return;
    const question = questionField.value.trim();
    if (!question) return;
    if (question.includes('\0') || new TextEncoder().encode(question).length > 768) {
      setQuestionError('Enter a question of at most 768 UTF-8 bytes.');
      return;
    }
    setQuestionError('');
    jumpToLatest();
    questionField.value = '';
    chat.submit(question);
    questionField.focus();
  }

  return (
    <main class="flex h-full min-h-0 bg-canvas text-ink">
      <Title>{chat.mode() === 'pdfs' ? 'Ask PDFs' : 'General chat'} | Local Forge</Title>
      <div class={{ 'min-h-0 min-w-0 flex-1 flex-col': true, 'hidden lg:flex': !!activeCitation(), flex: !activeCitation() }}>
        <Show when={chat.selected()?.title}>
          {(title) => (
            <header class="shrink-0 px-3 pt-3 sm:px-6 md:sr-only">
              <h1 class={`${dialogueClass} truncate text-base font-semibold leading-7 text-muted`} title={title()}>{title()}</h1>
            </header>
          )}
        </Show>
        <div class="relative flex min-h-0 flex-1 flex-col">
          <div
            ref={transcript}
            id="conversation-transcript"
            role="region"
            aria-label="Conversation transcript"
            tabindex="0"
            class={['min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent sm:px-6', {
              'flex flex-col': welcome(),
            }]}
            onScroll={(event) => updateTranscriptFollow(event.currentTarget)}
          >
            <Show when={welcome()}>
              <ChatWelcome mode={chat.mode()} usePrompt={(prompt) => {
                if (questionField) questionField.value = prompt;
                chat.saveDraft(prompt);
                setQuestionError('');
                questionField?.focus();
              }} />
            </Show>
            <div class={`${dialogueClass} space-y-5 py-4 empty:hidden sm:py-6`}>
              <For each={chat.selected()?.turns} keyed={(turn) => turn.id}>
                {(turn) => (
                  <Turn
                    turn={turn()}
                    canRetry={canAsk(turnScope(turn()))}
                    focusComposer={() => questionField?.focus()}
                    refreshScope={(trigger) => {
                      void readiness.check();
                      openScopePicker(trigger);
                    }}
                    openSource={(source, trigger) => setOpenCitation({ source, trigger, chatId: chat.selectedId() })}
                    expandedCitation={activeCitation()?.trigger.id}
                  />
                )}
              </For>
            </div>
          </div>
          <Show when={showJump()}>
            <div class="pointer-events-none absolute inset-x-0 bottom-2 flex justify-center">
              <button type="button" class={`${buttonClass} pointer-events-auto rounded-full shadow-sm`} onClick={() => {
                transcript?.focus({ preventScroll: true });
                jumpToLatest();
              }}>Jump to latest</button>
            </div>
          </Show>
        </div>
        <div class="shrink-0 px-3 pb-3 sm:px-6 sm:pb-5">
          <div class={dialogueClass}>
            <form class="space-y-2 rounded-2xl border border-control bg-panel p-2.5 shadow-sm focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20 sm:p-3" onSubmit={(event) => {
              event.preventDefault();
              sendQuestion();
            }}>
              <label for="question" class="sr-only">Question</label>
              <textarea
                ref={questionField}
                id="question"
                name="question"
                rows={2}
                placeholder={chat.mode() === 'general' ? 'Message General chat' : chat.selected() ? 'Ask a follow-up' : 'Ask about your PDFs'}
                aria-describedby={['send-hint', chat.mode() === 'pdfs' && 'library-readiness', questionError() && 'question-error'].filter(Boolean).join(' ')}
                aria-invalid={questionError() ? 'true' : undefined}
                class="block min-h-12 w-full max-h-32 resize-none rounded-md px-2 py-2 text-base leading-relaxed placeholder:text-muted focus-visible:outline-none field-sizing-content sm:min-h-14"
                onInput={(event) => {
                  chat.saveDraft(event.currentTarget.value, compositionEditor);
                  setQuestionError('');
                }}
                onCompositionStart={() => {
                  compositionEditor = chat.editorId();
                  setComposing(true);
                }}
                onCompositionEnd={(event) => {
                  if (compositionEditor !== undefined) chat.saveDraft(event.currentTarget.value, compositionEditor);
                  compositionEditor = undefined;
                  setComposing(false);
                }}
                onKeyDown={(event) => {
                  if (event.key !== 'Enter' || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey ||
                    event.isComposing || event.keyCode === 229 || compositionEditor !== undefined) return;
                  event.preventDefault();
                  sendQuestion();
                }}
              />
              <Show when={questionError()}><p id="question-error" role="alert" class="px-2 text-sm text-danger">{questionError()}</p></Show>
              <div class="flex items-end justify-between gap-x-2 gap-y-2">
                <div class="min-w-0 flex-1">
                  <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                    <Show when={chat.mode() === 'pdfs'}>
                      <button
                        type="button"
                        class={`${composerControlClass} inline-flex max-w-full items-center gap-1.5 text-left`}
                        aria-haspopup="dialog"
                        aria-label={`PDF scope, ${scopeLabel(chat.composerScope())}`}
                        disabled={chat.loading()}
                        onClick={(event) => openScopePicker(event.currentTarget)}
                      >
                        <svg aria-hidden="true" class="size-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                          <rect x="8" y="3" width="12" height="15" rx="2" />
                          <path d="M16 21H6a2 2 0 0 1-2-2V8" />
                        </svg>
                        <span class="truncate">{scopeLabel(chat.composerScope())}</span>
                      </button>
                    </Show>
                    <Show when={!chat.selected()}>
                      <label class="inline-flex items-center gap-1.5 text-xs font-medium text-muted">
                        <span class="sr-only">Chat mode</span>
                        <select class={composerControlClass} value={chat.mode()} onChange={(event) => {
                          chat.setDraftMode(event.currentTarget.value === 'general' ? 'general' : 'pdfs');
                        }}>
                          <option value="pdfs">Ask PDFs</option>
                          <option value="general">General chat</option>
                        </select>
                      </label>
                    </Show>
                  </div>
                </div>
                <div class="ml-auto flex shrink-0 items-center gap-2">
                  <Show when={selectedAttempt()} fallback={
                    <button type="submit" disabled={!canSend()} class={sendButtonClass}>
                      <span class="sr-only sm:not-sr-only">Send</span>
                      <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                        <path d="M12 19V5m-6 6 6-6 6 6" />
                      </svg>
                    </button>
                  }>
                    <button type="button" class="inline-flex min-h-11 items-center gap-2 rounded-xl bg-selected px-3 text-sm font-semibold text-accent hover:bg-subtle" onClick={() => {
                      chat.stop();
                      questionField?.focus();
                    }}>
                      <svg aria-hidden="true" class="size-3" viewBox="0 0 16 16" fill="currentColor"><rect x="2" y="2" width="12" height="12" rx="2" /></svg>
                      Stop
                    </button>
                  </Show>
                </div>
              </div>
            </form>
            <div class="mt-1.5 space-y-1 px-2">
              <Show when={chat.mode() === 'pdfs' && scopeFilenames(chat.composerScope())}>
                {(filenames) => <p class="line-clamp-2 text-xs text-muted wrap-anywhere" title={filenames()}>{filenames()}</p>}
              </Show>
              <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                <Show when={chat.mode() === 'pdfs'}><Readiness status={readiness} /></Show>
                <p id="send-hint" class="ml-auto text-xs text-muted max-sm:sr-only">Enter to send · Shift + Enter for a new line</p>
              </div>
              <Show when={chat.active() && !selectedAttempt()}>
                <button type="button" class={`${linkClass} text-sm`} onClick={() => chat.select(chat.active()?.chatId)}>Return to answering chat</button>
              </Show>
            </div>
          </div>
        </div>
      </div>
      <Show when={activeScopePicker()} keyed>
        {(picker) => (
          <DocumentScopePicker scope={picker.scope} close={(scope) => {
            if (activeScopePicker() !== picker) return;
            if (scope) chat.setScope(scope);
            setScopePicker(undefined);
            if (picker.trigger.isConnected) picker.trigger.focus();
            else questionField?.focus();
          }} />
        )}
      </Show>
      <Show when={activeCitation()} keyed>
        {(current) => (
          <CitationPreview
            source={current.source}
            newTabHref={current.chatId
              ? `${current.source.href}#${new URLSearchParams({ chat: current.chatId, citation: current.trigger.id })}`
              : current.source.href}
            close={closeCitation}
          />
        )}
      </Show>
    </main>
  );
}
