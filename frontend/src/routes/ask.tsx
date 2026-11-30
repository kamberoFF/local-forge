import { Title } from '@solidjs/meta';
import { useLocation, useNavigate } from '@solidjs/router';
import { createEffect, createMemo, createSignal, createUniqueId, For, Match, onSettled, Show, Switch } from 'solid-js';

import AnswerMarkdown from '../features/chat/AnswerMarkdown';
import { useChat } from '../features/chat/chat-context';
import { generationMessages, outcomeMessages } from '../features/chat/chat-feedback';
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
    <div id="library-readiness" class="text-sm text-slate-700" aria-live="polite">
      <Switch>
        <Match when={props.status.readiness().kind === 'checking'}>
          <p>Checking search readiness…</p>
        </Match>
        <Match when={props.status.current()}>
          {(status) => (
            <>
              <p>{readinessMessages[status()]}</p>
              <Show when={status() === 'empty'}>
                <a class="font-medium text-sky-800 underline" href={`${paths()}#upload-heading`}>Upload a PDF</a>
              </Show>
              <Show when={status() === 'preparing' || status() === 'needs_attention'}>
                <a class="font-medium text-sky-800 underline" href={paths()}>Open Documents</a>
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
            class="font-semibold text-sky-800 underline disabled:opacity-50"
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
      aria-labelledby={headingId}
      class="min-h-0 min-w-0 flex-1 space-y-4 overflow-y-auto overscroll-contain bg-slate-50 p-4 lg:w-1/2 lg:flex-none lg:border-l lg:border-slate-200"
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          props.close();
        }
      }}
    >
      <h2 ref={heading} id={headingId} tabindex="-1" class="text-lg font-bold wrap-break-word">
        {props.source.filename} · Page {props.source.page.pageNumber}
      </h2>
      <div class="flex flex-wrap items-center gap-3">
        <button type="button" class={buttonClass} onClick={() => props.close()}>Back to answer</button>
        <a class="text-sm font-medium text-sky-800 underline" href={props.newTabHref} target="_blank" rel="noopener">
          Open in new tab
        </a>
      </div>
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
}) {
  const chat = useChat();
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
    <article class="space-y-3" aria-labelledby={`question-${props.turn.id}`}>
      <h2 id={`question-${props.turn.id}`} class="ml-auto w-fit max-w-full rounded-2xl bg-slate-200 px-4 py-3 font-medium wrap-break-word whitespace-pre-wrap">
        {props.turn.question}
      </h2>
      <Show when={chat.mode() === 'pdfs'}>
        <p class="ml-auto max-w-full text-right text-xs text-slate-700 wrap-break-word">
          PDF scope · {scopeFilenames(turnScope(props.turn)) || scopeLabel(turnScope(props.turn))}
        </p>
      </Show>
      <Show when={props.turn.paragraphs.length}>
        <section aria-label="Answer" class="space-y-3 rounded-2xl border border-slate-200 bg-white px-4 py-3">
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
                        return (
                          <li>
                            <a
                              id={`citation-${props.turn.id}-${paragraphIndex}-${citationIndex()}`}
                              href={href}
                              aria-label={`[${number()}] ${filename} · Page ${page.pageNumber}`}
                              class="inline-block rounded-md bg-sky-50 px-2 py-1 text-sm font-medium text-sky-800 underline"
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
        </section>
      </Show>
      <div role="status" class="text-sm text-slate-700">
        <Switch>
          <Match when={outcome() === 'pending'}>
            <progress aria-label={generationMessages[chat.stage()]} class="mr-2 inline-block w-12 align-middle" />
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
        <p role="alert" class="text-sm text-red-700">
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
      <dialog ref={renameDialog} aria-labelledby="rename-chat-heading" class="m-auto w-[min(25rem,90vw)] rounded-xl bg-white p-5 shadow-xl backdrop:bg-slate-950/40">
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
          <input ref={nameField} id="chat-title" required maxlength={120} autofocus class="w-full rounded-lg border border-slate-300 p-2" />
          <Show when={error()}><p role="alert" class="text-sm text-red-700">{error()}</p></Show>
          <div class="flex justify-end gap-2">
            <button type="button" class={buttonClass} onClick={() => renameDialog?.close()}>Cancel</button>
            <button type="submit" class={buttonClass} disabled={saving()}>Save title</button>
          </div>
        </form>
      </dialog>
      <dialog ref={deleteDialog} aria-labelledby="delete-chat-heading" class="m-auto w-[min(25rem,90vw)] rounded-xl bg-white p-5 shadow-xl backdrop:bg-slate-950/40">
        <h2 id="delete-chat-heading" class="font-bold">Delete chat?</h2>
        <p class="my-3 text-sm">This removes the conversation from this browser profile.</p>
        <Show when={error()}><p role="alert" class="mb-3 text-sm text-red-700">{error()}</p></Show>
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
  const canSend = () => canAsk(chat.composerScope());
  const selectedAttempt = () => chat.active()?.chatId === chat.selectedId() && !!chat.active();
  let questionField: HTMLTextAreaElement | undefined;
  let transcript: HTMLDivElement | undefined;
  let followTranscript = true;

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
        if (target && transcript?.contains(target)) target.focus();
        else transcript?.focus();
        void navigate(paths.ask(), { replace: true, scroll: false });
      });
      return () => cancelAnimationFrame(frame);
    },
  );

  createEffect(
    () => ({ id: chat.selectedId(), turns: chat.selected()?.turns }),
    (next, previous) => {
      if (next.id !== previous?.id) followTranscript = true;
      if (transcript && followTranscript) transcript.scrollTop = transcript.scrollHeight;
    },
  );

  createEffect(
    () => chat.selectedId(),
    () => {
      if (questionField) questionField.value = '';
      setOpenCitation(undefined);
      setScopePicker(undefined);
    },
  );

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

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (!canSend() || !questionField) return;
    const question = questionField.value.trim();
    if (!question || question.includes('\0') || new TextEncoder().encode(question).length > 768) {
      setQuestionError('Enter a question of at most 768 UTF-8 bytes.');
      return;
    }
    setQuestionError('');
    followTranscript = true;
    questionField.value = '';
    chat.submit(question);
    questionField.focus();
  }

  return (
    <main class="flex h-full min-h-0 bg-slate-50">
      <Title>{chat.mode() === 'pdfs' ? 'Ask PDFs' : 'General chat'} | Local Forge</Title>
      <div class={{ 'min-h-0 min-w-0 flex-1 flex-col': true, 'hidden lg:flex': !!activeCitation(), flex: !activeCitation() }}>
        <header class="shrink-0 border-b border-slate-200 bg-white px-3 sm:px-6">
          <div class="mx-auto flex max-w-3xl flex-wrap items-center justify-between gap-2 py-2 sm:py-3">
            <div class="min-w-0">
              <Show when={chat.selected()}>
                {(selected) => <p class="text-xs font-medium text-slate-600">{selected().mode === 'pdfs' ? 'Ask PDFs' : 'General chat'}</p>}
              </Show>
              <h1 class="text-lg font-bold wrap-break-word sm:text-xl">{chat.selected()?.title ?? (chat.mode() === 'pdfs' ? 'Ask PDFs' : 'General chat')}</h1>
            </div>
            <Show when={chat.selected()}>
              {(selected) => <ChatActions conversation={selected()} onDelete={() => questionField?.focus()} />}
            </Show>
          </div>
        </header>
        <div
          ref={transcript}
          id="conversation-transcript"
          role="region"
          aria-label="Conversation transcript"
          tabindex="0"
          class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-sky-700 sm:px-6"
          onScroll={(event) => {
            const element = event.currentTarget;
            followTranscript = element.scrollHeight - element.scrollTop - element.clientHeight < 48;
          }}
        >
          <div class="mx-auto max-w-3xl space-y-6 py-4 sm:py-6">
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
                />
              )}
            </For>
          </div>
        </div>
        <form class="shrink-0 border-t border-slate-200 bg-white px-3 py-2 sm:px-6 sm:py-3" onSubmit={submit}>
          <div class="mx-auto max-w-3xl space-y-2">
            <Show when={!chat.selected()}>
              <label class="flex items-center gap-2 text-sm font-medium">
                Chat mode
                <select class="rounded-lg border border-slate-300 bg-white p-1.5" value={chat.mode()} onChange={(event) => {
                  chat.setDraftMode(event.currentTarget.value === 'general' ? 'general' : 'pdfs');
                }}>
                  <option value="pdfs">Ask PDFs</option>
                  <option value="general">General chat</option>
                </select>
              </label>
            </Show>
            <Show when={chat.mode() === 'pdfs'}>
              <div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <button
                  type="button"
                  class={buttonClass}
                  aria-haspopup="dialog"
                  aria-label={`PDF scope, ${scopeLabel(chat.composerScope())}`}
                  disabled={chat.loading()}
                  onClick={(event) => openScopePicker(event.currentTarget)}
                >
                  PDF scope · {scopeLabel(chat.composerScope())}
                </button>
                <Show when={scopeFilenames(chat.composerScope())}>
                  {(filenames) => <span class="line-clamp-2 min-w-0 max-w-full text-xs text-slate-700 wrap-break-word" title={filenames()}>{filenames()}</span>}
                </Show>
              </div>
            </Show>
            <div class="flex items-end gap-2">
              <div class="min-w-0 flex-1">
                <label for="question" class="sr-only">Question</label>
                <textarea
                  ref={questionField}
                  id="question"
                  name="question"
                  rows={2}
                  placeholder="Enter a question"
                  required
                  aria-describedby={chat.mode() === 'pdfs' ? 'library-readiness' : undefined}
                  class="block w-full resize-none rounded-xl border border-slate-300 p-2.5"
                  onInput={() => setQuestionError('')}
                />
              </div>
              <Show when={selectedAttempt()} fallback={
                <button type="submit" disabled={!canSend()} class="rounded-lg bg-slate-900 px-3 py-2 text-sm font-semibold text-white hover:bg-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-700 disabled:opacity-50">
                  {chat.mode() === 'pdfs' ? 'Ask PDFs' : 'Send'}
                </button>
              }>
                <button type="button" class={buttonClass} onClick={() => {
                  chat.stop();
                  questionField?.focus();
                }}>Stop</button>
              </Show>
            </div>
            <Show when={questionError()}><p role="alert" class="text-sm text-red-700">{questionError()}</p></Show>
            <Show when={chat.active() && !selectedAttempt()}>
              <button type="button" class="text-sm font-medium text-sky-800 underline" onClick={() => chat.select(chat.active()?.chatId)}>Return to answering chat</button>
            </Show>
            <Show when={chat.mode() === 'pdfs'}><Readiness status={readiness} /></Show>
          </div>
        </form>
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
