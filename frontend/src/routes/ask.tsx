import { Title } from '@solidjs/meta';
import { createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';

import { askDocuments } from '../features/documents/answer-api';
import type { AnswerParagraph } from '../features/documents/answer-api';
import { DocumentApiError, getLibraryReadiness } from '../features/documents/api';
import type { LibraryReadiness } from '../features/documents/api';
import { paths } from '../router';

type NumberedCitation = AnswerParagraph['citations'][number] & { number: number };
type CitedParagraph = { text: string; citations: NumberedCitation[] };

type AnswerState =
  | { kind: 'idle' | 'insufficient' }
  | { kind: 'request-failed'; message: string }
  | { kind: 'streaming' | 'answered'; paragraphs: CitedParagraph[] }
  | { kind: 'incomplete'; paragraphs: CitedParagraph[]; message: string };

type AnswerRequest = {
  controller: AbortController;
  paragraphs: CitedParagraph[];
  citationNumbers: Map<string, number>;
};

const interrupted = 'Answer incomplete. You can ask again.';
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

export default function Ask() {
  const [answer, setAnswer] = createSignal<AnswerState>({ kind: 'idle' });
  const [readiness, setReadiness] = createSignal<ReadinessCheck>({ kind: 'checking' });
  const [checkingReadiness, setCheckingReadiness] = createSignal(false);
  let active: AnswerRequest | undefined;
  const readinessController = new AbortController();
  let readinessTimer: ReturnType<typeof setTimeout> | undefined;
  let lastKnownReadiness: LibraryReadiness | undefined;
  let checking = false;

  function currentReadiness() {
    const current = readiness();
    return current.kind === 'current' ? current.status : undefined;
  }

  function staleReadiness() {
    const current = readiness();
    return current.kind === 'unavailable' ? current.lastKnown : undefined;
  }

  async function checkReadiness() {
    const { signal } = readinessController;
    if (checking || signal.aborted) return;
    checking = true;
    setCheckingReadiness(true);
    try {
      const status = await getLibraryReadiness(signal);
      if (signal.aborted) return;
      lastKnownReadiness = status;
      setReadiness({ kind: 'current', status });
      readinessTimer = setTimeout(() => void checkReadiness(), status === 'preparing' ? 1500 : 5000);
    } catch {
      if (!signal.aborted) setReadiness({ kind: 'unavailable', lastKnown: lastKnownReadiness });
    } finally {
      checking = false;
      if (!signal.aborted) setCheckingReadiness(false);
    }
  }

  onSettled(() => {
    void checkReadiness();
    return () => {
      active?.controller.abort();
      readinessController.abort();
      clearTimeout(readinessTimer);
    };
  });

  function cancel() {
    if (!active) return;
    const request = active;
    active = undefined;
    request.controller.abort();
    setAnswer({
      kind: 'incomplete',
      paragraphs: request.paragraphs,
      message: 'Answer incomplete. Request canceled.',
    });
  }

  async function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }) {
    event.preventDefault();
    if (active || currentReadiness() !== 'ready') return;
    const field = new FormData(event.currentTarget).get('question');
    const question = typeof field === 'string' ? field.trim() : '';
    if (!question || question.includes('\0') || new TextEncoder().encode(question).length > 768) {
      setAnswer({
        kind: 'request-failed',
        message: 'Enter a question of at most 768 UTF-8 bytes.',
      });
      return;
    }

    const request: AnswerRequest = {
      controller: new AbortController(),
      paragraphs: [],
      citationNumbers: new Map(),
    };
    const { signal } = request.controller;
    active = request;
    setAnswer({ kind: 'streaming', paragraphs: [] });

    try {
      for await (const result of askDocuments(question, signal)) {
        if (signal.aborted) return;
        switch (result.type) {
          case 'paragraph': {
            const citations = result.citations.map((citation) => {
              const number = request.citationNumbers.get(citation.chunkId)
                ?? request.citationNumbers.size + 1;
              request.citationNumbers.set(citation.chunkId, number);
              return { ...citation, number };
            });
            request.paragraphs = [...request.paragraphs, { text: result.text, citations }];
            setAnswer({ kind: 'streaming', paragraphs: request.paragraphs });
            break;
          }
          case 'done':
            setAnswer(result.outcome === 'answered'
              ? { kind: 'answered', paragraphs: request.paragraphs }
              : { kind: 'insufficient' });
            break;
          case 'error':
            setAnswer({ kind: 'incomplete', paragraphs: request.paragraphs, message: interrupted });
            break;
        }
      }
    } catch (error) {
      if (signal.aborted) return;
      setAnswer(error instanceof DocumentApiError
        ? { kind: 'request-failed', message: error.message }
        : { kind: 'incomplete', paragraphs: request.paragraphs, message: interrupted });
    } finally {
      if (active === request) active = undefined;
    }
  }

  function paragraphs() {
    const current = answer();
    return 'paragraphs' in current ? current.paragraphs : [];
  }

  function message() {
    const current = answer();
    return 'message' in current ? current.message : '';
  }

  return (
    <main class="min-h-screen bg-slate-50 px-4 py-10 text-left text-slate-900 sm:py-16">
      <Title>Ask PDFs | Local Forge</Title>
      <div class="mx-auto max-w-2xl">
        <h1 class="text-4xl font-bold tracking-tight">Ask PDFs</h1>
        <form
          class="mt-8 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm sm:p-8"
          onSubmit={submit}
        >
          <label for="question" class="block font-medium">Question</label>
          <textarea
            id="question"
            name="question"
            class="mt-2 block w-full rounded-lg border border-slate-300 p-3"
            rows={3}
            required
            aria-describedby="library-readiness"
          />
          <div class="mt-4 flex flex-wrap gap-3">
            <button
              type="submit"
              class="rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
              disabled={currentReadiness() !== 'ready' || answer().kind === 'streaming'}
            >
              Ask PDFs
            </button>
            <Show when={answer().kind === 'streaming'}>
              <button
                type="button"
                class="rounded-lg border border-slate-300 px-4 py-2.5 text-sm font-semibold hover:bg-slate-50"
                onClick={cancel}
              >
                Cancel
              </button>
            </Show>
          </div>
          <div id="library-readiness" class="mt-4 text-sm text-slate-700" aria-live="polite">
            <Switch>
              <Match when={readiness().kind === 'checking'}>
                <p>Checking search readiness…</p>
              </Match>
              <Match when={currentReadiness()}>
                {(status) => (
                  <>
                    <p>{readinessMessages[status()]}</p>
                    <Show when={status() === 'empty'}>
                      <a class="text-sky-800 underline" href={`${paths()}#upload-heading`}>Upload a PDF</a>
                    </Show>
                    <Show when={status() === 'preparing' || status() === 'needs_attention'}>
                      <a class="text-sky-800 underline" href={paths()}>Open Documents</a>
                    </Show>
                  </>
                )}
              </Match>
              <Match when={readiness().kind === 'unavailable'}>
                <p>Could not check search readiness.</p>
                <Show when={staleReadiness()}>
                  {(status) => (
                    <>
                      <p>Last known readiness is stale.</p>
                      <p>{readinessMessages[status()]}</p>
                    </>
                  )}
                </Show>
                <button
                  type="button"
                  class="mt-2 font-semibold text-sky-800 underline disabled:opacity-50"
                  disabled={checkingReadiness()}
                  onClick={() => void checkReadiness()}
                >
                  {checkingReadiness() ? 'Checking…' : 'Retry readiness check'}
                </button>
              </Match>
            </Switch>
          </div>
        </form>

        <div aria-live="polite">
          <Show when={paragraphs().length}>
            <section
              aria-labelledby="answer-heading"
              class="mt-5 space-y-4 rounded-2xl border border-slate-200 bg-white p-6 sm:p-8"
            >
              <h2 id="answer-heading" class="text-xl font-semibold">Answer</h2>
              <For each={paragraphs()}>
                {(paragraph) => (
                  <div>
                    <p class="break-words whitespace-pre-wrap leading-relaxed">{paragraph.text}</p>
                    <ul class="mt-2 flex flex-wrap gap-2" aria-label="Sources">
                      <For each={paragraph.citations}>
                        {(citation) => (
                          <li class="min-w-0">
                            <a
                              href={`${paths.documents(citation.documentId).pages(citation.pageNumber)}?start=${citation.displayRange.start}&end=${citation.displayRange.end}`}
                              target="_blank"
                              rel="noopener"
                              aria-label={`[${citation.number}] ${citation.filename || 'Uploaded PDF'} · Page ${citation.pageNumber}`}
                              class="inline-block break-words rounded-md bg-sky-50 px-2 py-1 text-sm font-medium text-sky-800 underline"
                            >
                              [{citation.number}]
                            </a>
                          </li>
                        )}
                      </For>
                    </ul>
                  </div>
                )}
              </For>
            </section>
          </Show>
          <Show when={answer().kind === 'streaming'}>
            <p class="mt-4 text-sm text-slate-600">Looking for an answer…</p>
          </Show>
          <Show when={answer().kind === 'answered'}>
            <p class="mt-4 text-sm text-slate-600">Answer complete.</p>
          </Show>
          <Show when={answer().kind === 'insufficient'}>
            <p class="mt-4 text-sm text-slate-700">The indexed documents don’t provide enough evidence to answer.</p>
          </Show>
        </div>
        <Show when={message()}>
          <p role="alert" class="mt-4 text-sm text-red-700">{message()}</p>
        </Show>
      </div>
    </main>
  );
}
