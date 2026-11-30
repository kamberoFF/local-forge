import { useLocation, useNavigate } from '@solidjs/router';
import { createEffect, createMemo, createSignal, For, Loading, onSettled, Show } from 'solid-js';
import type { ParentProps } from 'solid-js';

import { paths } from '../../router';
import { parseTheme, readTheme, saveTheme } from '../../theme';
import Activity from '../documents/Activity';
import UploadDialog from '../documents/UploadDialog';
import { useChat } from './chat-context';
import { generationMessages, outcomeMessages } from './chat-feedback';
import { askModeHref, modeFromSearch } from './chat-navigation';

export const buttonClass = 'min-h-9 rounded-lg border border-control bg-panel px-3 py-1.5 text-sm font-medium text-ink hover:bg-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:opacity-50 pointer-coarse:min-h-11';

const navLinkClass = 'flex min-h-10 items-center justify-center gap-2 rounded-lg px-1 py-1.5 text-center text-sm font-medium whitespace-nowrap text-ink hover:bg-subtle aria-[current=page]:bg-selected aria-[current=page]:text-accent pointer-coarse:min-h-11 md:justify-start md:px-2 md:text-left';

function ThemeSelector() {
  const [theme, setTheme] = createSignal(readTheme());
  createEffect(theme, (next) => {
    document.documentElement.dataset.theme = next;
  });

  return (
    <label class="flex items-center gap-2 text-xs font-medium text-muted">
      Theme
      <select class={buttonClass} value={theme()} onChange={(event) => {
        const next = parseTheme(event.currentTarget.value);
        setTheme(next);
        saveTheme(next);
      }}>
        <option value="system">System</option>
        <option value="light">Light</option>
        <option value="dark">Dark</option>
      </select>
    </label>
  );
}

function HistoryPanel(props: { open: (id?: string) => void }) {
  const chat = useChat();
  const history = createMemo(() => chat.chats().toSorted((a, b) => b.updatedAt - a.updatedAt));

  return (
    <div class="flex min-h-0 flex-1 flex-col gap-4">
      <button type="button" class={buttonClass} disabled={chat.loading()} onClick={() => props.open()}>New chat</button>
      <nav aria-label="Chat history" class="min-h-0 flex-1 overflow-auto overscroll-contain">
        <h2 class="mb-1 px-2 text-xs font-semibold text-muted">Chat history</h2>
        <ul class="space-y-1">
          <For each={history()} keyed={(item) => item.id}>
            {(item) => (
              <li>
                <button
                  type="button"
                  class="min-h-9 w-full rounded-lg px-2 py-1.5 text-left text-sm wrap-anywhere hover:bg-subtle focus-visible:-outline-offset-2 aria-[current=true]:bg-selected aria-[current=true]:text-accent pointer-coarse:min-h-11"
                  aria-current={chat.selectedId() === item().id ? 'true' : undefined}
                  onClick={() => props.open(item().id)}
                >
                  {item().title}
                  <Show when={chat.active()?.chatId === item().id}>
                    <span class="block text-xs font-semibold text-accent"> Answering</span>
                  </Show>
                </button>
              </li>
            )}
          </For>
        </ul>
        <Show when={chat.loading()}><p role="status" class="px-2 text-sm text-muted">Loading chat history…</p></Show>
      </nav>
    </div>
  );
}

export default function WorkspaceShell(props: ParentProps) {
  const chat = useChat();
  const navigate = useNavigate();
  const location = useLocation();
  const inChat = () => location.pathname === paths.ask();
  const requestedMode = () => inChat() ? modeFromSearch(location.search) : undefined;
  const currentMode = () => chat.loading() ? requestedMode() ?? chat.mode() : chat.mode();

  createEffect(
    () => {
      if (chat.loading()) return;
      const requested = requestedMode();
      const actual = chat.mode();
      const recentId = requested && requested !== actual
        ? chat.chats().filter((item) => item.mode === requested)
          .toSorted((left, right) => right.updatedAt - left.updatedAt)[0]?.id
        : undefined;
      return { requested, actual, recentId, search: location.search, hash: location.hash };
    },
    (route, previous) => {
      if (!route?.requested || route.requested === route.actual) return;
      if (route.requested !== previous?.requested) {
        chat.openMode(route.requested, route.recentId);
        return;
      }
      // History and composer actions can change modes within the current route.
      const search = new URLSearchParams(route.search);
      search.set('mode', route.actual);
      void navigate(`${paths.ask()}?${search}${route.hash}`, { replace: true, scroll: false });
    },
  );

  const backgroundUpdate = createMemo(() => {
    const generation = chat.generation();
    if (!generation || (inChat() && chat.selectedId() === generation.chat.id)) return '';
    const { outcome } = generation.turn;
    const message = outcome === 'pending' ? generationMessages[chat.stage()] : outcomeMessages[outcome];
    return `${generation.chat.title}. ${message}`;
  });
  let workspace: HTMLDivElement | undefined;
  let drawer: HTMLDialogElement | undefined;

  onSettled(() => {
    const viewport = window.visualViewport;
    const resize = () => workspace?.style.setProperty('--workspace-height', `${viewport?.height ?? window.innerHeight}px`);
    resize();
    viewport?.addEventListener('resize', resize);
    window.addEventListener('resize', resize);
    return () => {
      viewport?.removeEventListener('resize', resize);
      window.removeEventListener('resize', resize);
    };
  });

  function openChat(id?: string) {
    if (drawer?.open) drawer.close();
    if (id) chat.select(id);
    else chat.newChat(inChat() ? chat.mode() : 'pdfs');
    if (!inChat()) void navigate(paths.ask(), { scroll: false });
  }

  return (
    <div ref={workspace} class="flex h-[var(--workspace-height,100dvh)] min-h-0 flex-col bg-canvas text-left text-ink">
      <header class="flex min-h-15 shrink-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-line bg-panel px-3 py-2 sm:px-5">
        <a href={paths()} aria-label="Local Forge home"
          class="flex min-h-10 items-center gap-2 rounded-lg text-lg font-semibold tracking-tight hover:text-accent pointer-coarse:min-h-11">
          <span class="grid size-8 shrink-0 place-items-center rounded-lg bg-accent text-on-accent" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">
              <path d="m12 3 9 5-9 5-9-5 9-5Z M3 13l9 5 9-5 M3 18l9 5 9-5" />
            </svg>
          </span>
          Local Forge
        </a>
        <div class="flex flex-wrap items-center gap-2 sm:gap-3">
          <Activity />
          <button type="button" class={`${buttonClass} md:hidden`} aria-haspopup="dialog"
            onClick={() => drawer?.showModal()}>Chats</button>
          <ThemeSelector />
        </div>
      </header>
      <p role="status" class="sr-only">{backgroundUpdate()}</p>
      <Show when={chat.storageError()}>
        <p role="alert" class="shrink-0 border-b border-line bg-warning-soft px-4 py-2 text-sm text-warning">{chat.storageError()}</p>
      </Show>
      <div class="flex min-h-0 flex-1 flex-col md:flex-row">
        <aside class="flex min-h-0 shrink-0 flex-col gap-4 border-b border-line bg-sidebar p-2 md:w-47 md:border-r md:border-b-0 md:p-3">
          <nav aria-label="Workspace" class="grid grid-cols-3 gap-1 md:flex md:flex-col">
            <a class={navLinkClass} href={paths()} aria-current={location.pathname === paths() ? 'page' : undefined}>
              <svg aria-hidden="true" class="hidden size-4 shrink-0 min-[480px]:block" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                <rect x="8" y="3" width="12" height="15" rx="2" />
                <path d="M16 21H6a2 2 0 0 1-2-2V8" />
              </svg>
              Documents
            </a>
            <a class={navLinkClass} href={askModeHref('pdfs')} aria-current={inChat() && currentMode() === 'pdfs' ? 'page' : undefined}>
              <svg aria-hidden="true" class="hidden size-4 shrink-0 min-[480px]:block" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                <path d="M6 18l-3 3V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2Z" />
              </svg>
              Ask PDFs
            </a>
            <a class={navLinkClass} href={askModeHref('general')} aria-current={inChat() && currentMode() === 'general' ? 'page' : undefined}>
              <svg aria-hidden="true" class="hidden size-4 shrink-0 min-[480px]:block" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                <path d="M5 15l-3 3V5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2ZM7 18v1a2 2 0 0 0 2 2h7l4 2V11a2 2 0 0 0-2-2" />
              </svg>
              General chat
            </a>
          </nav>
          <div class="hidden min-h-0 flex-1 flex-col border-t border-line pt-4 md:flex">
            <HistoryPanel open={openChat} />
          </div>
        </aside>
        <div class="min-h-0 min-w-0 flex-1 overflow-auto">
          <Loading fallback={<main class="px-4 py-12">Loading…</main>}>
            {props.children}
          </Loading>
        </div>
      </div>
      <dialog
        ref={drawer}
        aria-label="Saved chats"
        class="fixed inset-y-0 left-0 m-0 h-full max-h-none w-72 max-w-[85vw] border-r border-line bg-sidebar p-4 text-ink backdrop:bg-scrim open:flex open:flex-col open:gap-4"
      >
        <button type="button" class={`${buttonClass} self-end`} autofocus onClick={() => drawer?.close()}>Close chats</button>
        <HistoryPanel open={openChat} />
      </dialog>
      <UploadDialog />
    </div>
  );
}
