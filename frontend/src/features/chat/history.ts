import type { AnswerParagraph } from '../documents/answer-api';
import { allIndexedPdfs } from '../documents/document-scope';
import type { DocumentScope } from '../documents/document-scope';

export type ChatMode = 'pdfs' | 'general';
export type TurnOutcome =
  | 'pending' | 'answered' | 'insufficient' | 'unavailable' | 'scope_unavailable'
  | 'failed' | 'stopped' | 'interrupted';
export type ChatTurn = {
  id: string;
  attemptId: string;
  question: string;
  scope?: DocumentScope;
  outcome: TurnOutcome;
  paragraphs: Pick<AnswerParagraph, 'text' | 'citations'>[];
};
export type Conversation = {
  id: string;
  title: string;
  mode: ChatMode;
  updatedAt: number;
  turns: ChatTurn[];
};

export function turnScope(turn: ChatTurn | undefined): DocumentScope {
  return turn?.scope ?? allIndexedPdfs;
}

const chatStore = 'chats';
const selectionStore = 'selection';
const selectedKey = 'selected';

function read<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function completed(transaction: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onabort = () => reject(transaction.error);
  });
}

export async function openHistory() {
  const request = indexedDB.open('local-forge-chat', 1);
  request.onupgradeneeded = () => {
    request.result.createObjectStore(chatStore, { keyPath: 'id' });
    request.result.createObjectStore(selectionStore);
  };
  const db = await read(request);
  db.onversionchange = () => db.close();
  return {
    async load() {
      const transaction = db.transaction([chatStore, selectionStore]);
      const [chats, selected]: [Conversation[], string | undefined] = await Promise.all([
        read(transaction.objectStore(chatStore).getAll()),
        read(transaction.objectStore(selectionStore).get(selectedKey)),
      ]);
      return { chats, selected };
    },
    create(chat: Conversation) {
      const transaction = db.transaction([chatStore, selectionStore], 'readwrite');
      transaction.objectStore(chatStore).add(chat);
      transaction.objectStore(selectionStore).put(chat.id, selectedKey);
      return completed(transaction);
    },
    change(id: string, update: (chat: Conversation) => Conversation) {
      const transaction = db.transaction(chatStore, 'readwrite');
      const store = transaction.objectStore(chatStore);
      const request: IDBRequest<Conversation | undefined> = store.get(id);
      request.onsuccess = () => {
        if (request.result) store.put(update(request.result));
      };
      return completed(transaction);
    },
    select(id: string | undefined) {
      const transaction = db.transaction(selectionStore, 'readwrite');
      const store = transaction.objectStore(selectionStore);
      if (id) store.put(id, selectedKey);
      else store.delete(selectedKey);
      return completed(transaction);
    },
    remove(id: string) {
      const transaction = db.transaction([chatStore, selectionStore], 'readwrite');
      transaction.objectStore(chatStore).delete(id);
      const selection = transaction.objectStore(selectionStore);
      const request = selection.get(selectedKey);
      request.onsuccess = () => {
        if (request.result === id) selection.delete(selectedKey);
      };
      return completed(transaction);
    },
    close: () => db.close(),
  };
}
