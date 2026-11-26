import { useLocation, useNavigate } from '@solidjs/router';
import { createMemo, For, Loading, onSettled, Show } from 'solid-js';
import type { ParentProps } from 'solid-js';

import { paths } from '../../router';
import UploadStatus from '../documents/UploadStatus';
import { useChat } from './chat-context';
import { generationMessages, outcomeMessages } from './chat-feedback';

export const buttonClass = 'rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-700 disabled:opacity-50';

function HistoryPanel(props: { open: (id?: string) => void }) {
  const chat = useChat();
  const history = createMemo(() => chat.chats().toSorted((a, b) => b.updatedAt - a.updatedAt));

  return (
    <div class="flex min-h-0 flex-1 flex-col gap-5">
      <button class={buttonClass} disabled={chat.loading()} onClick={() => props.open()}>New chat</button>
      <nav aria-label="Chat history" class="min-h-0 flex-1 overflow-auto">
        <h2 class="mb-2 px-2 text-xs font-semibold text-slate-600">Chat history</h2>
        <ul class="space-y-1">
          <For each={history()} keyed={(item) => item.id}>
            {(item) => (
              <li>
                <button
                  class="w-full rounded-lg px-2 py-2 text-left text-sm break-words hover:bg-slate-200 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-sky-700 aria-[current=true]:bg-slate-200"
                  aria-current={chat.selectedId() === item().id ? 'true' : undefined}
                  onClick={() => props.open(item().id)}
                >
                  {item().title}
                  <Show when={chat.active()?.chatId === item().id}>
                    <span class="block text-xs font-semibold text-sky-800"> Answering</span>
                  </Show>
                </button>
              </li>
            )}
          </For>
        </ul>
        <Show when={chat.loading()}><p role="status" class="px-2 text-sm">Loading chat history…</p></Show>
      </nav>
    </div>
  );
}

export default function WorkspaceShell(props: ParentProps) {
  const chat = useChat();
  const navigate = useNavigate();
  const location = useLocation();
  const backgroundUpdate = createMemo(() => {
    const generation = chat.generation();
    if (!generation || (location.pathname === paths.ask() && chat.selectedId() === generation.chat.id)) return '';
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
    else chat.newChat();
    if (location.pathname !== paths.ask()) void navigate(paths.ask(), { scroll: false });
  }

  return (
    <div ref={workspace} class="flex h-[var(--workspace-height,100dvh)] min-h-0 flex-col bg-slate-50 text-left text-slate-900">
      <header class="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-3 py-2 sm:px-5">
        <div class="flex items-center gap-3">
          <button type="button" class={`${buttonClass} md:hidden`} onClick={() => drawer?.showModal()}>Chats</button>
          <span class="font-bold tracking-tight">Local Forge</span>
        </div>
        <nav aria-label="Workspace" class="flex gap-1 text-sm font-medium">
          <a class="rounded-lg px-3 py-2 hover:bg-slate-100 aria-[current=page]:bg-slate-100" href={paths()}
            aria-current={location.pathname === paths() ? 'page' : undefined}>Documents</a>
          <a class="rounded-lg px-3 py-2 hover:bg-slate-100 aria-[current=page]:bg-slate-100" href={paths.ask()}
            aria-current={location.pathname === paths.ask() ? 'page' : undefined}>Ask PDFs</a>
        </nav>
      </header>
      <div class="max-h-[25dvh] shrink-0 overflow-auto"><UploadStatus /></div>
      <p role="status" class="sr-only">{backgroundUpdate()}</p>
      <Show when={chat.storageError()}>
        <p role="alert" class="shrink-0 border-b border-amber-200 bg-amber-50 px-4 py-2 text-sm">{chat.storageError()}</p>
      </Show>
      <div class="flex min-h-0 flex-1">
        <aside class="hidden w-64 shrink-0 flex-col border-r border-slate-200 bg-slate-100 p-4 md:flex" aria-label="Saved chats">
          <HistoryPanel open={openChat} />
        </aside>
        <div class="min-w-0 flex-1 overflow-auto">
          <Loading fallback={<main class="px-4 py-12">Loading…</main>}>
            {props.children}
          </Loading>
        </div>
      </div>
      <dialog
        ref={drawer}
        aria-label="Saved chats"
        class="fixed inset-y-0 left-0 m-0 h-full max-h-none w-72 max-w-[85vw] border-0 bg-slate-100 p-4 backdrop:bg-slate-950/40 open:flex open:flex-col open:gap-4"
      >
        <button type="button" class={`${buttonClass} self-end`} autofocus onClick={() => drawer?.close()}>Close chats</button>
        <HistoryPanel open={openChat} />
      </dialog>
    </div>
  );
}
