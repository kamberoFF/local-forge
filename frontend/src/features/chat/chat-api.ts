import { readNdjson } from '../../ndjson';
import { conversationBody } from './conversation-input';
import type { HistoryTurn } from './conversation-input';

type ChatEvent =
  | { type: 'delta'; text: string }
  | { type: 'done' | 'error' };

export class GeneralChatUnavailable extends Error {}

export async function* askGeneral({
  prompt, history, signal, onReady,
}: {
  prompt: string;
  history: readonly HistoryTurn[];
  signal: AbortSignal;
  onReady: () => void;
}): AsyncGenerator<ChatEvent> {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: conversationBody({ prompt }, history).body,
    signal,
  }).catch(() => {
    throw new GeneralChatUnavailable();
  });
  if (!response.ok) throw new GeneralChatUnavailable();
  if (!signal.aborted) onReady();
  for await (const record of readNdjson(response, signal)) {
    if (typeof record === 'object' && record !== null && 'type' in record) {
      if (record.type === 'done') {
        yield { type: 'done' };
        return;
      }
      if (record.type === 'error' && 'message' in record && typeof record.message === 'string') {
        yield { type: 'error' };
        return;
      }
      if (record.type === 'delta' && 'text' in record && typeof record.text === 'string' && !record.text.includes('\0')) {
        yield { type: 'delta', text: record.text };
        continue;
      }
    }
    throw new Error('The server returned an invalid chat event.');
  }
}
