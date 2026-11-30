import { createContext, createSignal, onSettled, useContext } from 'solid-js';
import type { ParentProps } from 'solid-js';

import { StreamInterrupted } from '../../ndjson';
import { askDocuments, DocumentScopeUnavailable } from '../documents/answer-api';
import { DocumentApiError } from '../documents/api';
import type { DocumentScope } from '../documents/document-scope';
import { askGeneral, GeneralChatUnavailable } from './chat-api';
import type { generationMessages } from './chat-feedback';
import { recentHistory } from './conversation-input';
import { openHistory, turnScope } from './history';
import type { ChatMode, ChatTurn, Conversation, TurnOutcome } from './history';

type GenerationStage = keyof typeof generationMessages;
type Attempt = {
  chatId: string;
  id: string;
  controller: AbortController;
  received?: ChatTurn['paragraphs'];
};
type History = Awaited<ReturnType<typeof openHistory>>;

function createWorkspace() {
  const [chats, setChats] = createSignal<Conversation[]>([]);
  const [selectedId, setSelectedId] = createSignal<string>();
  const [draftMode, setDraftMode] = createSignal<ChatMode>('pdfs');
  const [drafts, setDrafts] = createSignal(new Map<string, string>());
  const [scopeOverride, setScope] = createSignal<DocumentScope>();
  const [loading, setLoading] = createSignal(true);
  const [storageError, setStorageError] = createSignal('');
  const [active, setActive] = createSignal<Attempt>();
  const [lastGeneration, setLastGeneration] = createSignal<{ chatId: string; turnId: string }>();
  const [stage, setStage] = createSignal<GenerationStage>('preparing');
  const selected = () => chats().find((chat) => chat.id === selectedId());
  const mode = () => selected()?.mode ?? draftMode();
  const editorId = () => selectedId() ?? mode();
  const draftText = () => drafts().get(editorId()) ?? '';
  const composerScope = () => scopeOverride() ?? turnScope(selected()?.turns.at(-1));
  const generation = () => {
    const target = lastGeneration();
    if (!target) return;
    const chat = chats().find(({ id }) => id === target.chatId);
    const turn = chat?.turns.find(({ id }) => id === target.turnId);
    if (chat && turn) return { chat, turn };
  };
  let history: History | undefined;

  onSettled(() => {
    let disposed = false;
    void (async () => {
      let opened: History | undefined;
      try {
        opened = await openHistory();
        if (disposed) return;
        const saved = await opened.load();
        if (disposed) return;
        history = opened;
        setChats(saved.chats);
        setSelectedId(saved.chats.some(({ id }) => id === saved.selected) ? saved.selected : undefined);
      } catch {
        if (!disposed) setStorageError('Could not open saved chats. Changes are available in this tab only.');
      } finally {
        if (opened !== history) opened?.close();
        if (!disposed) setLoading(false);
      }
    })();
    return () => {
      disposed = true;
      active()?.controller.abort();
      history?.close();
    };
  });

  async function persist(write: (storage: History) => Promise<void>) {
    if (!history) return true;
    try {
      await write(history);
      return true;
    } catch {
      setStorageError('Could not save changes to chat history.');
      return false;
    }
  }

  function updateChat(id: string, update: (chat: Conversation) => Conversation) {
    setChats((items) => items.map((chat) => chat.id === id ? update(chat) : chat));
  }

  function changeChat(id: string, update: (chat: Conversation) => Conversation) {
    updateChat(id, update);
    return persist((storage) => storage.change(id, update));
  }

  function select(id: string | undefined) {
    if (id !== selectedId()) setScope(undefined);
    setSelectedId(id);
    void persist((storage) => storage.select(id));
  }

  function saveDraft(text: string, id = editorId()) {
    setDrafts((previous) => {
      if ((previous.get(id) ?? '') === text) return previous;
      const next = new Map(previous);
      if (text) next.set(id, text);
      else next.delete(id);
      return next;
    });
  }

  function newChat(mode: ChatMode = 'pdfs') {
    setScope(undefined);
    setDraftMode(mode);
    select(undefined);
  }

  function openMode(requested: ChatMode) {
    if (mode() === requested) return;
    const recent = chats().filter((chat) => chat.mode === requested)
      .toSorted((left, right) => right.updatedAt - left.updatedAt)[0];
    if (recent) select(recent.id);
    else newChat(requested);
  }

  async function rename(id: string, title: string) {
    const update = (chat: Conversation) => ({ ...chat, title });
    if (!await persist((storage) => storage.change(id, update))) return false;
    updateChat(id, update);
    return true;
  }

  function updateTurn(attempt: Attempt, update: (turn: ChatTurn) => ChatTurn) {
    return (chat: Conversation) => ({
      ...chat,
      turns: chat.turns.map((turn) => turn.attemptId === attempt.id ? update(turn) : turn),
    });
  }

  function stop() {
    const attempt = active();
    if (!attempt) return;
    setActive(undefined);
    attempt.controller.abort();
    void changeChat(attempt.chatId, updateTurn(attempt, (turn) => ({
      ...turn, paragraphs: attempt.received ?? turn.paragraphs, outcome: 'stopped',
    })));
  }

  async function remove(id: string) {
    if (active()?.chatId === id) stop();
    if (!await persist((storage) => storage.remove(id))) return false;
    saveDraft('', id);
    if (selectedId() === id) {
      setScope(undefined);
      setDraftMode(mode());
      setSelectedId(undefined);
    }
    setChats((items) => items.filter((chat) => chat.id !== id));
    return true;
  }

  async function generate({
    chat, turn, preceding, saved,
  }: {
    chat: Conversation;
    turn: ChatTurn;
    preceding: readonly ChatTurn[];
    saved: Promise<boolean>;
  }) {
    const attempt: Attempt = { chatId: chat.id, id: turn.attemptId, controller: new AbortController() };
    const signal = attempt.controller.signal;
    setStage('saving');
    setActive(attempt);
    setLastGeneration({ chatId: chat.id, turnId: turn.id });
    const current = () => !signal.aborted && active() === attempt;
    async function commitTurn(update: (turn: ChatTurn) => ChatTurn) {
      const updateConversation = updateTurn(attempt, update);
      await persist((storage) => storage.change(attempt.chatId, updateConversation));
      if (current()) updateChat(attempt.chatId, updateConversation);
    }
    async function append(paragraphs: ChatTurn['paragraphs']) {
      attempt.received = paragraphs;
      setStage('writing');
      await commitTurn((turn) => ({ ...turn, paragraphs }));
    }

    let outcome: TurnOutcome = 'failed';
    try {
      await saved;
      if (!current()) return;
      setStage('requesting');
      if (chat.mode === 'pdfs') {
        const scope = turnScope(turn);
        const context = recentHistory(preceding, scope);
        let paragraphs: ChatTurn['paragraphs'] = [];
        for await (const event of askDocuments({
          question: turn.question, scope, history: context, signal,
          onProgress: (stage) => {
            if (!signal.aborted) setStage(stage);
          },
        })) {
          if (!current()) return;
          if (event.type === 'paragraph') {
            paragraphs = [...paragraphs, { text: event.text, citations: event.citations }];
            await append(paragraphs);
          } else if (event.type === 'done') {
            outcome = event.outcome === 'answered' ? 'answered' : 'insufficient';
          }
        }
      } else {
        let text = '';
        for await (const event of askGeneral({
          prompt: turn.question, history: recentHistory(preceding), signal,
          onReady: () => {
            if (!signal.aborted) setStage('preparing');
          },
        })) {
          if (!current()) return;
          if (event.type === 'delta') {
            text += event.text;
            if (text.trim()) await append([{ text, citations: [] }]);
          } else if (event.type === 'done' && text.trim()) {
            outcome = 'answered';
          }
        }
      }
    } catch (error) {
      if (current()) {
        if (error instanceof StreamInterrupted) outcome = 'interrupted';
        if (error instanceof DocumentApiError || error instanceof GeneralChatUnavailable) outcome = 'unavailable';
        if (error instanceof DocumentScopeUnavailable) outcome = 'scope_unavailable';
      }
    } finally {
      if (current()) {
        await commitTurn((turn) => ({ ...turn, outcome }));
        if (current()) setActive(undefined);
      }
    }
  }

  function submit(question: string) {
    if (active() || loading()) return;
    saveDraft('');
    const id = crypto.randomUUID();
    const turn: ChatTurn = {
      id, attemptId: id, question, outcome: 'pending', paragraphs: [],
      ...(mode() === 'pdfs' ? { scope: composerScope() } : {}),
    };
    const existing = selected();
    const updatedAt = Date.now();
    if (existing) {
      const saved = changeChat(existing.id, (chat) => ({ ...chat, updatedAt, turns: [...chat.turns, turn] }));
      void generate({ chat: existing, turn, preceding: existing.turns, saved });
    } else {
      const title = Array.from(question.replace(/\s+/g, ' '));
      const chat: Conversation = {
        id: crypto.randomUUID(),
        title: title.length > 60 ? title.slice(0, 59).join('') + '…' : title.join(''),
        mode: mode(),
        updatedAt,
        turns: [turn],
      };
      setChats((items) => [...items, chat]);
      setSelectedId(chat.id);
      const saved = persist((storage) => storage.create(chat));
      void generate({ chat, turn, preceding: [], saved });
    }
  }

  function retry(turn: ChatTurn) {
    const chat = selected();
    if (active() || !chat) return;
    const index = chat.turns.findIndex((item) => item.attemptId === turn.attemptId);
    if (index < 0) return;
    const attemptId = crypto.randomUUID();
    const updatedAt = Date.now();
    const saved = changeChat(chat.id, (chat) => ({
      ...chat,
      updatedAt,
      turns: chat.turns.map((item) => item.attemptId === turn.attemptId
        ? { ...item, attemptId, outcome: 'pending' } : item),
    }));
    void generate({ chat, turn: { ...turn, attemptId }, preceding: chat.turns.slice(0, index), saved });
  }

  return {
    chats, selected, selectedId, loading, storageError, active, stage, generation,
    mode, openMode, setDraftMode, editorId, draftText, saveDraft, composerScope, setScope, newChat, select, rename, remove,
    submit, stop, retry,
  };
}

const ChatContext = createContext<ReturnType<typeof createWorkspace>>();

export function ChatProvider(props: ParentProps) {
  const workspace = createWorkspace();
  return <ChatContext value={workspace}>{props.children}</ChatContext>;
}

export function useChat() {
  const workspace = useContext(ChatContext);
  if (!workspace) throw new Error('ChatProvider is required.');
  return workspace;
}
