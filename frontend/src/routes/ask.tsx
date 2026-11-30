import { Title } from '@solidjs/meta';
import { useLocation, useNavigate } from '@solidjs/router';
import { createEffect, createMemo, createSignal, createUniqueId, For, Match, onSettled, Show, Switch } from 'solid-js';

import AnswerMarkdown from '../features/chat/AnswerMarkdown';
import { useChat } from '../features/chat/chat-context';
import { generationMessages, outcomeMessages } from '../features/chat/chat-feedback';
import { useCopyFeedback } from '../features/chat/copy-feedback';
import { turnScope } from '../features/chat/history';
import type { ChatTurn, Conversation } from '../features/chat/history';
import { buttonClass } from '../features/chat/WorkspaceShell';
import DocumentScopePicker from '../features/documents/DocumentScopePicker';
import SourcePreview from '../features/documents/SourcePreview';
import { scopeFilenames, scopeLabel } from '../features/documents/document-scope';
import type { DocumentScope } from '../features/documents/document-scope';
import { getLibraryReadiness, parseDocumentPage, parsePageRange } from '../features/documents/api';
import type { DocumentPageReference, LibraryReadiness, PageRange } from '../features/documents/api';
import { paths } from '../router';

const dialogueClass = 'mx-auto w-full max-w-[44rem]';
const linkClass = 'font-medium text-accent underline underline-offset-2 hover:text-accent-hover';
const primaryButtonClass = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg bg-accent px-3.5 py-2 text-sm font-semibold text-on-accent hover:bg-accent-hover disabled:bg-subtle disabled:text-soft';
const dialogClass = 'm-auto max-h-[85dvh] w-[min(25rem,calc(100%-1.5rem))] overflow-y-auto rounded-xl border border-line bg-panel p-5 text-ink shadow-xl backdrop:bg-scrim';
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
  return (
    <div id="library-readiness" class="flex flex-wrap gap-x-2 text-xs text-muted" aria-live="polite">
      <Switch>
        <Match when={props.status.readiness().kind === 'checking'}>
          <p>Checking search readiness…</p>
        </Match>
        <Match when={props.status.current()}>
          {(status) => (
            <>
              <p>{readinessMessages[status()]}</p>
              <Show when={status() === 'empty'}>
                <a class={linkClass} href={`${paths()}#upload-heading`}>Upload a PDF</a>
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
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="text-sm font-medium text-muted">PDF source</p>
          <button type="button" class={buttonClass} onClick={() => props.close()}>Back to answer</button>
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
              class="min-h-9 rounded-md px-2 text-xs font-semibold text-accent hover:bg-selected pointer-coarse:min-h-11"
              onClick={() => void clipboard.copy(props.turn.paragraphs.map(({ text }) => text).join('\n\n'))}
            >
              Copy answer Markdown
            </button>
            <span role="status" class="text-xs text-muted empty:sr-only">{clipboard.feedback()}</span>
          </div>
        </section>
      </Show>
      <div role="status" class="flex items-center gap-2 text-sm text-muted empty:sr-only">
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

function ChatActions(props: { conversation: Conversation; onDelete: () => void }) {
  const chat = useChat();
  const [error, setError] = createSignal('');
  const [saving, setSaving] = createSignal(false);
  let renameDialog: HTMLDialogElement | undefined;
  let deleteDialog: HTMLDialogElement | undefined;
  let nameField: HTMLInputElement | undefined;
  return (
    <div class="flex shrink-0 gap-2">
      <button type="button" class={buttonClass} onClick={() => {
        setError('');
        if (nameField) nameField.value = props.conversation.title;
        renameDialog?.showModal();
        nameField?.select();
      }}>Rename</button>
      <button type="button" class={buttonClass} onClick={() => {
        setError('');
        deleteDialog?.showModal();
      }}>Delete</button>
      <dialog ref={renameDialog} aria-labelledby="rename-chat-heading" class={dialogClass}>
        <h2 id="rename-chat-heading" class="mb-3 font-bold">Rename chat</h2>
        <form class="space-y-3" onSubmit={async (event) => {
          event.preventDefault();
          const title = nameField?.value.trim();
          if (!title || saving()) return;
          setSaving(true);
          const renamed = await chat.rename(props.conversation.id, title);
          setSaving(false);
          if (renamed) renameDialog?.close();
          else setError('Could not rename this chat. Try again.');
        }}>
          <label for="chat-title" class="block text-sm font-medium">Chat title</label>
          <input ref={nameField} id="chat-title" required maxlength={120} autofocus class="w-full rounded-lg border border-control bg-canvas p-2" />
          <Show when={error()}><p role="alert" class="text-sm text-danger">{error()}</p></Show>
          <div class="flex justify-end gap-2">
            <button type="button" class={buttonClass} onClick={() => renameDialog?.close()}>Cancel</button>
            <button type="submit" class={primaryButtonClass} disabled={saving()}>Save title</button>
          </div>
        </form>
      </dialog>
      <dialog ref={deleteDialog} aria-labelledby="delete-chat-heading" class={dialogClass}>
        <h2 id="delete-chat-heading" class="font-bold">Delete chat?</h2>
        <p class="my-3 text-sm">This removes the conversation from this browser profile.</p>
        <Show when={error()}><p role="alert" class="mb-3 text-sm text-danger">{error()}</p></Show>
        <div class="flex justify-end gap-2">
          <button type="button" autofocus class={buttonClass} onClick={() => deleteDialog?.close()}>Cancel</button>
          <button type="button" class={buttonClass} disabled={saving()} onClick={async () => {
            const id = props.conversation.id;
            setSaving(true);
            const deleted = await chat.remove(id);
            setSaving(false);
            if (deleted) {
              if (deleteDialog?.open) deleteDialog.close();
              props.onDelete();
            } else setError('Could not delete this chat. Try again.');
          }}>Delete chat</button>
        </div>
      </dialog>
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
        <header class="shrink-0 border-b border-line bg-panel px-3 sm:px-6">
          <div class={`${dialogueClass} flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-2 sm:py-3`}>
            <div class="min-w-0">
              <Show when={chat.selected()}>
                {(selected) => <p class="text-xs font-medium text-muted">{selected().mode === 'pdfs' ? 'Ask PDFs' : 'General chat'}</p>}
              </Show>
              <h1 class="text-lg font-semibold wrap-anywhere sm:text-2xl">{chat.selected()?.title ?? (chat.mode() === 'pdfs' ? 'Ask PDFs' : 'General chat')}</h1>
            </div>
            <Show when={chat.selected()}>
              {(selected) => <ChatActions conversation={selected()} onDelete={() => questionField?.focus()} />}
            </Show>
          </div>
        </header>
        <div class="relative flex min-h-0 flex-1 flex-col">
          <div
            ref={transcript}
            id="conversation-transcript"
            role="region"
            aria-label="Conversation transcript"
            tabindex="0"
            class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent sm:px-6"
            onScroll={(event) => updateTranscriptFollow(event.currentTarget)}
          >
            <div class={`${dialogueClass} space-y-5 py-4 sm:py-6`}>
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
          <form class={`${dialogueClass} space-y-2 rounded-xl border border-control bg-panel p-2.5 sm:p-3`} onSubmit={(event) => {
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
              aria-describedby={chat.mode() === 'pdfs' ? 'send-hint library-readiness' : 'send-hint'}
              aria-invalid={questionError() ? 'true' : undefined}
              class="block min-h-14 w-full max-h-32 resize-none rounded-md p-1.5 text-base placeholder:text-muted field-sizing-content"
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
            <Show when={questionError()}><p role="alert" class="text-sm text-danger">{questionError()}</p></Show>
            <div class="flex flex-wrap items-end justify-between gap-x-3 gap-y-2">
              <div class="min-w-0 flex-1 basis-52 space-y-1">
                <div class="flex min-w-0 flex-wrap items-center gap-2">
                  <Show when={chat.mode() === 'pdfs'}>
                    <button
                      type="button"
                      class={`${buttonClass} inline-flex max-w-full items-center gap-2 text-left`}
                      aria-haspopup="dialog"
                      aria-label={`PDF scope, ${scopeLabel(chat.composerScope())}`}
                      disabled={chat.loading()}
                      onClick={(event) => openScopePicker(event.currentTarget)}
                    >
                      <svg aria-hidden="true" class="size-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                        <rect x="8" y="3" width="12" height="15" rx="2" />
                        <path d="M16 21H6a2 2 0 0 1-2-2V8" />
                      </svg>
                      <span>PDF scope · {scopeLabel(chat.composerScope())}</span>
                    </button>
                  </Show>
                  <Show when={!chat.selected()}>
                    <label class="inline-flex items-center gap-1.5 text-xs font-medium text-muted">
                      <span class="sr-only">Chat mode</span>
                      <select class={`${buttonClass} px-2`} value={chat.mode()} onChange={(event) => {
                        chat.setDraftMode(event.currentTarget.value === 'general' ? 'general' : 'pdfs');
                      }}>
                        <option value="pdfs">Ask PDFs</option>
                        <option value="general">General chat</option>
                      </select>
                    </label>
                  </Show>
                </div>
                <Show when={chat.mode() === 'pdfs' && scopeFilenames(chat.composerScope())}>
                  {(filenames) => <p class="line-clamp-2 text-xs text-muted wrap-anywhere" title={filenames()}>{filenames()}</p>}
                </Show>
                <p id="send-hint" class="text-xs text-muted max-sm:sr-only">Enter to send · Shift + Enter for a new line</p>
              </div>
              <div class="ml-auto flex shrink-0 items-center gap-2">
                <Show when={selectedAttempt()} fallback={
                  <button type="submit" disabled={!canSend()} class={primaryButtonClass}>
                    Send
                    <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                      <path d="M12 19V5m-6 6 6-6 6 6" />
                    </svg>
                  </button>
                }>
                  <button type="button" class={`${buttonClass} inline-flex min-h-11 items-center gap-2 bg-selected text-accent`} onClick={() => {
                    chat.stop();
                    questionField?.focus();
                  }}>
                    <svg aria-hidden="true" class="size-3" viewBox="0 0 16 16" fill="currentColor"><rect x="2" y="2" width="12" height="12" rx="2" /></svg>
                    Stop
                  </button>
                </Show>
              </div>
            </div>
            <Show when={chat.active() && !selectedAttempt()}>
              <button type="button" class={`${linkClass} text-sm`} onClick={() => chat.select(chat.active()?.chatId)}>Return to answering chat</button>
            </Show>
            <Show when={chat.mode() === 'pdfs'}><Readiness status={readiness} /></Show>
          </form>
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
