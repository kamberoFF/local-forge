import { sameScope } from '../documents/document-scope';
import type { DocumentScope } from '../documents/document-scope';
import { turnScope } from './history';
import type { ChatTurn } from './history';

const maxHistoryTurns = 2;
const maxMessageBytes = 768;
const maxBodyBytes = 8 * 1024;
const encoder = new TextEncoder();

export type HistoryTurn = readonly [
  { role: 'user'; content: string },
  { role: 'assistant'; content: string },
];

function historyText(text: string) {
  const bytes = encoder.encode(text.replaceAll('\0', '').trim());
  const decoder = new TextDecoder();
  if (bytes.length <= maxMessageBytes) return decoder.decode(bytes);
  // In streaming mode the decoder withholds an incomplete final code point.
  return decoder.decode(bytes.subarray(0, maxMessageBytes), { stream: true }).trimEnd();
}

export function recentHistory(preceding: readonly ChatTurn[], scope?: DocumentScope) {
  const history: HistoryTurn[] = [];
  for (let index = preceding.length - 1; index >= 0 && history.length < maxHistoryTurns; index--) {
    const turn = preceding[index];
    if (scope && !sameScope(scope, turnScope(turn))) break;
    if (turn.outcome !== 'answered') continue;
    const question = historyText(turn.question);
    const answer = historyText(turn.paragraphs.map(({ text }) => text).join('\n\n'));
    if (question && answer) {
      history.unshift([
        { role: 'user', content: question },
        { role: 'assistant', content: answer },
      ]);
    }
  }
  return history;
}

export function conversationBody(
  input: { question: string; document_ids?: readonly string[] } | { prompt: string },
  history: readonly HistoryTurn[],
) {
  for (let start = 0; start < history.length; start++) {
    const body = JSON.stringify({ ...input, history: history.slice(start).flat() });
    if (encoder.encode(body).length <= maxBodyBytes) return { body, contextual: true };
  }
  return { body: JSON.stringify(input), contextual: false };
}
