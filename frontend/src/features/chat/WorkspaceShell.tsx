import { useLocation, useNavigate } from '@solidjs/router';
import { createEffect, createMemo, createSignal, createUniqueId, For, Loading, onSettled, Show } from 'solid-js';
import type { ParentProps } from 'solid-js';

import DialogCloseButton from '../../DialogCloseButton';
import { paths } from '../../router';
import { confirmDangerClass } from '../../ui-actions';
import { applyTheme, parseTheme, readTheme, saveTheme } from '../../theme';
import Activity from '../documents/Activity';
import UploadDialog from '../documents/UploadDialog';
import { useChat } from './chat-context';
import { generationMessages, outcomeMessages } from './chat-feedback';
import { askModeHref, modeFromSearch } from './chat-navigation';
import type { ChatMode, Conversation } from './history';

export const buttonClass = 'min-h-9 rounded-lg border border-control bg-panel px-3 py-1.5 text-sm font-medium text-ink hover:bg-subtle focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:opacity-50 pointer-coarse:min-h-11';

const navLinkClass = 'flex min-h-10 items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm font-medium text-ink hover:bg-subtle aria-[current=page]:bg-selected aria-[current=page]:text-accent pointer-coarse:min-h-11';

const themeIconPaths = {
  system: 'M6 4h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm6 13v3m-4 0h8',
  light: 'M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm0-13v2m0 14v2M3 12h2m14 0h2M5.6 5.6 7 7m10 10 1.4 1.4m0-12.8L17 7M7 17l-1.4 1.4',
  dark: 'M20.5 14.4A8.8 8.8 0 0 1 9.6 3.5 8.8 8.8 0 1 0 20.5 14.4Z',
};

function ThemeSelector() {
  const [theme, setTheme] = createSignal(readTheme());
  createEffect(theme, applyTheme);

  return (
    <label class="relative inline-flex items-center">
      <span class="sr-only">Theme</span>
      <svg aria-hidden="true" class="pointer-events-none absolute left-2.5 size-4 text-accent forced-colors:text-[CanvasText]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
        <path d={themeIconPaths[theme()]} />
      </svg>
      <select class="min-h-10 w-28 appearance-none rounded-full border border-line bg-subtle pr-7 pl-8 text-sm font-medium text-ink hover:border-control focus-visible:outline-offset-2 motion-safe:transition-colors pointer-coarse:min-h-11 forced-colors:border-[ButtonText]" value={theme()} onChange={(event) => {
        const next = parseTheme(event.currentTarget.value);
        setTheme(next);
        saveTheme(next);
      }}>
        <option value="system">System</option>
        <option value="light">Light</option>
        <option value="dark">Dark</option>
      </select>
      <svg aria-hidden="true" class="pointer-events-none absolute right-2.5 size-3.5 text-muted forced-colors:text-[CanvasText]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="m6 9 6 6 6-6" />
      </svg>
    </label>
  );
}

const sidebarMin = 224;
const sidebarMax = 384;
const sidebarDefault = 248;
const sidebarKey = 'local-forge-sidebar-width';

function readSidebarWidth() {
  try {
    const saved = Number(localStorage.getItem(sidebarKey));
    if (Number.isInteger(saved) && saved >= sidebarMin && saved <= sidebarMax) return saved;
  } catch {
    // The width can still be changed for the current session.
  }
  return sidebarDefault;
}

function HistoryPanel(props: { activeId: string | undefined; open: (id?: string) => void }) {
  const chat = useChat();
  const history = createMemo(() => chat.chats().toSorted((a, b) => b.updatedAt - a.updatedAt));
  const [target, setTarget] = createSignal<Pick<Conversation, 'id' | 'title'>>();
  const [error, setError] = createSignal('');
  const [saving, setSaving] = createSignal(false);
  const titleId = createUniqueId();
  const renameId = createUniqueId();
  const deleteId = createUniqueId();
  const warningId = createUniqueId();
  let renameDialog: HTMLDialogElement | undefined;
  let deleteDialog: HTMLDialogElement | undefined;
  let nameField: HTMLInputElement | undefined;
  let newChat: HTMLButtonElement | undefined;
  let cancelDelete: HTMLButtonElement | undefined;
  const iconAction = 'grid min-h-8 min-w-8 place-items-center rounded-md text-muted hover:bg-canvas focus-visible:-outline-offset-2 pointer-coarse:min-h-11 pointer-coarse:min-w-10';
  const dialogClass = 'm-auto max-h-[85dvh] w-[min(26rem,calc(100%-1.5rem))] overflow-y-auto rounded-xl border border-line bg-panel p-5 text-ink shadow-xl backdrop:bg-scrim';

  function openAction(action: 'rename' | 'delete', conversation: Conversation) {
    setError('');
    setTarget({ id: conversation.id, title: conversation.title });
    if (action === 'rename') {
      if (nameField) nameField.value = conversation.title;
      renameDialog?.showModal();
      nameField?.select();
    } else {
      deleteDialog?.showModal();
      cancelDelete?.focus();
    }
  }

  return (
    <div class="flex min-h-0 flex-1 flex-col gap-3">
      <button ref={newChat} type="button" class={`${buttonClass} flex items-center justify-start gap-2`} disabled={chat.loading()} onClick={() => props.open()}>
        <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
          <path d="M12 5v14M5 12h14" />
        </svg>
        New chat
      </button>
      <nav aria-label="Chat history" class="min-h-0 flex-1 overflow-auto overscroll-contain">
        <h2 class="mb-1 px-2 text-xs font-semibold text-muted">Chat history</h2>
        <ul class="space-y-0.5">
          <For each={history()} keyed={(item) => item.id}>
            {(item) => (
              <li class={['flex min-w-0 items-center rounded-lg border-l-2', {
                'border-accent bg-selected': props.activeId === item().id,
                'border-transparent hover:bg-subtle focus-within:bg-subtle': props.activeId !== item().id,
              }]}>
                <button
                  type="button"
                  class="min-h-9 min-w-0 flex-1 rounded-md py-1.5 pr-1 pl-2 text-left text-sm focus-visible:-outline-offset-2 aria-[current=true]:font-semibold pointer-coarse:min-h-11"
                  aria-current={props.activeId === item().id ? 'true' : undefined}
                  title={item().title}
                  onClick={() => props.open(item().id)}
                >
                  <span class="block truncate">{item().title}</span>
                  <Show when={chat.active()?.chatId === item().id}>
                    <span class="block text-xs font-semibold text-accent">Answering</span>
                  </Show>
                </button>
                <button type="button" class={iconAction} aria-label={`Rename chat: ${item().title}`} title="Rename chat"
                  aria-haspopup="dialog" onClick={() => openAction('rename', item())}>
                  <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                    <path d="m15 6 3 3m-12 9 1-4L17 4l3 3-10 10-4 1Z" />
                  </svg>
                </button>
                <button type="button" class={`${iconAction} hover:bg-danger-soft hover:text-danger`} aria-label={`Delete chat: ${item().title}`} title="Delete chat"
                  aria-haspopup="dialog" onClick={() => openAction('delete', item())}>
                  <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5" />
                  </svg>
                </button>
              </li>
            )}
          </For>
        </ul>
        <Show when={chat.loading()}><p role="status" class="px-2 text-sm text-muted">Loading chat history…</p></Show>
        <Show when={!chat.loading() && !history().length}><p class="px-2 text-sm text-muted">No saved chats yet.</p></Show>
      </nav>
      <dialog ref={renameDialog} aria-labelledby={renameId} class={dialogClass} onCancel={(event) => {
        if (saving()) event.preventDefault();
      }}>
        <h2 id={renameId} class="mb-3 text-lg font-semibold">Rename chat</h2>
        <form class="space-y-3" onSubmit={async (event) => {
          event.preventDefault();
          const title = nameField?.value.trim();
          const current = target();
          if (!title || !current || saving()) return;
          setSaving(true);
          setError('');
          const renamed = await chat.rename(current.id, title);
          setSaving(false);
          if (renamed) renameDialog?.close();
          else setError('Could not rename this chat. Try again.');
        }}>
          <label for={titleId} class="block text-sm font-medium">Chat title</label>
          <input ref={nameField} id={titleId} required maxlength={120} autofocus class="w-full rounded-lg border border-control bg-canvas p-2" />
          <Show when={error()}><p role="alert" class="text-sm text-danger">{error()}</p></Show>
          <div class="flex flex-wrap justify-end gap-2">
            <button type="button" class={buttonClass} disabled={saving()} onClick={() => renameDialog?.close()}>Cancel</button>
            <button type="submit" class="min-h-9 rounded-lg bg-accent px-3 py-1.5 text-sm font-semibold text-on-accent hover:bg-accent-hover disabled:opacity-50 pointer-coarse:min-h-11" disabled={saving()}>Save title</button>
          </div>
        </form>
      </dialog>
      <dialog ref={deleteDialog} aria-labelledby={deleteId} aria-describedby={warningId} class={dialogClass} onCancel={(event) => {
        if (saving()) event.preventDefault();
      }}>
        <h2 id={deleteId} class="text-lg font-semibold">Delete chat?</h2>
        <p id={warningId} class="my-3 text-sm wrap-anywhere text-muted">
          Permanently remove <strong>{target()?.title}</strong> from this browser profile?
        </p>
        <Show when={error()}><p role="alert" class="mb-3 text-sm text-danger">{error()}</p></Show>
        <div class="flex flex-wrap justify-end gap-2">
          <button ref={cancelDelete} type="button" autofocus class={buttonClass} disabled={saving()} onClick={() => deleteDialog?.close()}>Cancel</button>
          <button type="button" class={confirmDangerClass} disabled={saving()} onClick={async () => {
            const current = target();
            if (!current || saving()) return;
            setSaving(true);
            setError('');
            const deleted = await chat.remove(current.id);
            setSaving(false);
            if (deleted) {
              deleteDialog?.close();
              newChat?.focus();
            } else setError('Could not delete this chat. Try again.');
          }}>Delete chat</button>
        </div>
      </dialog>
    </div>
  );
}

function WorkspaceNavigation(props: {
  documents: boolean;
  mode: ChatMode | undefined;
  chooseMode: (event: MouseEvent, mode: ChatMode) => void;
  leave: (event: MouseEvent) => void;
}) {
  return (
    <nav aria-label="Workspace" class="grid gap-1">
      <a class={navLinkClass} href={paths()} onClick={(event) => props.leave(event)} aria-current={props.documents ? 'page' : undefined}>
        <svg aria-hidden="true" class="size-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <rect x="8" y="3" width="12" height="15" rx="2" />
          <path d="M16 21H6a2 2 0 0 1-2-2V8" />
        </svg>
        Documents
      </a>
      <a class={navLinkClass} href={askModeHref('pdfs')} onClick={(event) => props.chooseMode(event, 'pdfs')} aria-current={props.mode === 'pdfs' ? 'page' : undefined}>
        <svg aria-hidden="true" class="size-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <path d="M6 18l-3 3V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2Z" />
        </svg>
        Ask PDFs
      </a>
      <a class={navLinkClass} href={askModeHref('general')} onClick={(event) => props.chooseMode(event, 'general')} aria-current={props.mode === 'general' ? 'page' : undefined}>
        <svg aria-hidden="true" class="size-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <path d="M5 15l-3 3V5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2ZM7 18v1a2 2 0 0 0 2 2h7l4 2V11a2 2 0 0 0-2-2" />
        </svg>
        General chat
      </a>
    </nav>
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
      return { requested: requestedMode(), selected: chat.selectedId(), mode: chat.mode() };
    },
    (route, previous) => {
      if (!route?.requested) return;
      if (route.requested !== previous?.requested) {
        chat.newChat(route.requested);
      } else if (route.selected || route.requested !== route.mode) {
        // Once a conversation is selected, reloading should restore that conversation.
        void navigate(paths.ask(), { replace: true, scroll: false });
      }
    },
  );

  const backgroundUpdate = createMemo(() => {
    const generation = chat.generation();
    if (!generation || (inChat() && chat.selectedId() === generation.chat.id)) return '';
    const { outcome } = generation.turn;
    const message = outcome === 'pending' ? generationMessages[chat.stage()] : outcomeMessages[outcome];
    return `${generation.chat.title}. ${message}`;
  });
  const [drawerOpen, setDrawerOpen] = createSignal(false);
  const [sidebarWidth, setSidebarWidth] = createSignal(sidebarDefault);
  const [availableWidth, setAvailableWidth] = createSignal(1200);
  const maxWidth = () => Math.min(sidebarMax, Math.max(sidebarMin, availableWidth() - 480));
  const renderedWidth = () => Math.min(sidebarWidth(), maxWidth());
  const sidebarId = createUniqueId();
  const drawerId = createUniqueId();
  const drawerTitleId = createUniqueId();
  const activeChatId = () => inChat() ? chat.selectedId() : undefined;
  let workspace: HTMLDivElement | undefined;
  let sidebar: HTMLElement | undefined;
  let drag: { pointerId: number; left: number; offset: number } | undefined;
  let drawer: HTMLDialogElement | undefined;
  let drawerTrigger: HTMLButtonElement | undefined;

  onSettled(() => {
    setSidebarWidth(readSidebarWidth());
    const viewport = window.visualViewport;
    const resize = () => {
      workspace?.style.setProperty('--workspace-height', `${viewport?.height ?? window.innerHeight}px`);
      setAvailableWidth(workspace?.clientWidth || window.innerWidth);
      if (drawer?.open && window.matchMedia('(min-width: 48rem)').matches) drawer.close();
    };
    resize();
    viewport?.addEventListener('resize', resize);
    window.addEventListener('resize', resize);
    return () => {
      viewport?.removeEventListener('resize', resize);
      window.removeEventListener('resize', resize);
    };
  });

  function changeSidebarWidth(width: number, save: boolean) {
    const next = Math.max(sidebarMin, Math.min(maxWidth(), Math.round(width)));
    setSidebarWidth(next);
    if (save) {
      try {
        localStorage.setItem(sidebarKey, String(next));
      } catch {
        // Keep the new width for the current session.
      }
    }
  }

  function isPlainClick(event: MouseEvent) {
    return !event.defaultPrevented && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
  }

  function closeOnNavigation(event: MouseEvent) {
    if (isPlainClick(event) && drawer?.open) drawer.close();
  }

  function chooseMode(event: MouseEvent, mode: ChatMode) {
    if (!isPlainClick(event)) return;
    closeOnNavigation(event);
    if (requestedMode() !== mode) return;
    event.preventDefault();
    if (!chat.loading()) chat.newChat(mode);
  }

  function openChat(id?: string) {
    if (drawer?.open) drawer.close();
    if (id) chat.select(id);
    else chat.newChat(inChat() ? chat.mode() : 'pdfs');
    if (!inChat()) void navigate(paths.ask(), { scroll: false });
  }

  return (
    <div ref={workspace} class="flex h-[var(--workspace-height,100dvh)] min-h-0 flex-col bg-canvas text-left text-ink">
      <header class="flex min-h-15 shrink-0 items-center justify-between gap-2 border-b border-line bg-panel px-2 py-2 sm:gap-4 sm:px-5">
        <div class="flex min-w-0 items-center gap-1 sm:gap-2">
          <button ref={drawerTrigger} type="button" aria-label="Open sidebar" aria-haspopup="dialog"
            aria-controls={drawerId} aria-expanded={drawerOpen() ? 'true' : 'false'}
            class="grid size-11 shrink-0 place-items-center rounded-lg hover:bg-subtle md:hidden"
            onClick={() => {
              drawer?.showModal();
              if (drawer?.open) setDrawerOpen(true);
            }}>
            <svg aria-hidden="true" class="size-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">
              <path d="M4 6h16M4 12h16M4 18h16" />
            </svg>
          </button>
          <a href={paths()} aria-label="Local Forge home"
            class="flex min-h-10 min-w-0 items-center gap-1.5 rounded-lg text-base font-semibold tracking-tight hover:text-accent sm:gap-2 sm:text-lg">
            <span class="grid size-8 shrink-0 place-items-center rounded-lg bg-accent text-on-accent" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">
                <path d="m12 3 9 5-9 5-9-5 9-5Z M3 13l9 5 9-5 M3 18l9 5 9-5" />
              </svg>
            </span>
            <span class="truncate">Local Forge</span>
          </a>
        </div>
        <div class="flex shrink-0 items-center gap-1 sm:gap-3">
          <Activity />
          <ThemeSelector />
        </div>
      </header>
      <p role="status" class="sr-only">{backgroundUpdate()}</p>
      <Show when={chat.storageError()}>
        <p role="alert" class="shrink-0 border-b border-line bg-warning-soft px-4 py-2 text-sm text-warning">{chat.storageError()}</p>
      </Show>
      <div class="flex min-h-0 flex-1 flex-col md:flex-row">
        <aside ref={sidebar} id={sidebarId} style={{ '--sidebar-width': `${renderedWidth()}px` }}
          class="relative hidden min-h-0 w-(--sidebar-width) shrink-0 flex-col gap-4 border-r border-line bg-sidebar p-3 md:flex">
          <div
            role="separator" aria-label="Resize sidebar" aria-orientation="vertical" aria-controls={sidebarId}
            aria-valuemin={sidebarMin} aria-valuemax={maxWidth()} aria-valuenow={renderedWidth()} tabindex={0}
            class="group absolute inset-y-0 -right-2 z-10 hidden w-4 cursor-col-resize touch-none select-none items-center justify-center focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent md:flex"
            onPointerDown={(event) => {
              if (event.button !== 0 || drag || !sidebar) return;
              const bounds = sidebar.getBoundingClientRect();
              drag = { pointerId: event.pointerId, left: bounds.left, offset: event.clientX - bounds.right };
              event.currentTarget.focus({ preventScroll: true });
              event.currentTarget.setPointerCapture(event.pointerId);
            }}
            onPointerMove={(event) => {
              if (drag?.pointerId === event.pointerId) changeSidebarWidth(event.clientX - drag.left - drag.offset, false);
            }}
            onPointerUp={(event) => {
              if (drag?.pointerId !== event.pointerId) return;
              changeSidebarWidth(event.clientX - drag.left - drag.offset, true);
              drag = undefined;
            }}
            onLostPointerCapture={() => { drag = undefined; }}
            onKeyDown={(event) => {
              const width = renderedWidth();
              switch (event.key) {
                case 'ArrowLeft': changeSidebarWidth(width - 16, true); break;
                case 'ArrowRight': changeSidebarWidth(width + 16, true); break;
                case 'Home': changeSidebarWidth(sidebarMin, true); break;
                case 'End': changeSidebarWidth(maxWidth(), true); break;
                default: return;
              }
              event.preventDefault();
            }}
          >
            <span aria-hidden="true" class="h-8 w-1 rounded-full bg-control group-hover:bg-accent group-focus-visible:bg-accent" />
          </div>
          <WorkspaceNavigation documents={location.pathname === paths()} mode={inChat() ? currentMode() : undefined}
            chooseMode={chooseMode} leave={closeOnNavigation} />
          <div class="flex min-h-0 flex-1 flex-col border-t border-line pt-4">
            <HistoryPanel activeId={activeChatId()} open={openChat} />
          </div>
        </aside>
        <div class="min-h-0 min-w-0 flex-1 overflow-auto">
          <Loading fallback={<main class="px-4 py-12">Loading…</main>}>
            {props.children}
          </Loading>
        </div>
      </div>
      <dialog
        ref={drawer} id={drawerId} aria-labelledby={drawerTitleId}
        class="fixed inset-y-0 left-0 m-0 h-dvh max-h-none w-80 max-w-[85vw] border-r border-line bg-sidebar p-4 text-ink shadow-xl backdrop:bg-scrim open:flex open:flex-col open:gap-4"
        onClose={() => {
          setDrawerOpen(false);
          drawerTrigger?.focus({ preventScroll: true });
        }}
        onClick={(event) => {
          if (event.target !== event.currentTarget) return;
          const bounds = event.currentTarget.getBoundingClientRect();
          if (event.clientX > bounds.right || event.clientX < bounds.left) event.currentTarget.close();
        }}
      >
        <div class="flex shrink-0 items-center justify-between gap-3">
          <h2 id={drawerTitleId} class="text-lg font-semibold">Workspace</h2>
          <DialogCloseButton autofocus label="Close sidebar" onClick={() => drawer?.close()} />
        </div>
        <WorkspaceNavigation documents={location.pathname === paths()} mode={inChat() ? currentMode() : undefined}
          chooseMode={chooseMode} leave={closeOnNavigation} />
        <div class="flex min-h-0 flex-1 flex-col border-t border-line pt-4">
          <HistoryPanel activeId={activeChatId()} open={openChat} />
        </div>
      </dialog>
      <UploadDialog />
    </div>
  );
}
