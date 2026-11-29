import { DocumentApiError, documentsPath, isDocumentId, parseDocumentPage } from './api';
import type { DocumentPageReference } from './api';
import { readNdjson } from '../../ndjson';
import { conversationBody } from '../chat/conversation-input';
import type { HistoryTurn } from '../chat/conversation-input';
import type { DocumentScope } from './document-scope';

type Citation = DocumentPageReference & {
  chunkId: string;
  filename: string | null;
  displayRange: { start: number; end: number };
};

export type AnswerParagraph = {
  type: 'paragraph';
  text: string;
  citations: Citation[];
};

type AnswerEvent =
  | AnswerParagraph
  | { type: 'done'; outcome: 'answered' | 'insufficient_evidence' }
  | { type: 'error'; code: string };

const scopeUnavailableCode = 'scope_unavailable';
export class DocumentScopeUnavailable extends Error {}

const progressStages = ['resolving', 'retrieving', 'preparing'] as const;
type ProgressStage = (typeof progressStages)[number];

function parseCitation(value: unknown): Citation {
  if (
    typeof value === 'object' &&
    value !== null &&
    'document_id' in value &&
    'page_number' in value &&
    'chunk_id' in value &&
    typeof value.chunk_id === 'string' &&
    isDocumentId(value.chunk_id) &&
    'filename' in value &&
    (typeof value.filename === 'string' || value.filename === null) &&
    'start_offset' in value &&
    typeof value.start_offset === 'number' &&
    Number.isSafeInteger(value.start_offset) &&
    value.start_offset >= 0 &&
    'end_offset' in value &&
    typeof value.end_offset === 'number' &&
    Number.isSafeInteger(value.end_offset) &&
    value.end_offset > value.start_offset
  ) {
    const page = parseDocumentPage(value.document_id, value.page_number);
    if (page) {
      const start = 'highlight_start_offset' in value ? value.highlight_start_offset : undefined;
      const end = 'highlight_end_offset' in value ? value.highlight_end_offset : undefined;
      const displayRange =
        typeof start === 'number' && Number.isSafeInteger(start) &&
        typeof end === 'number' && Number.isSafeInteger(end) &&
        start >= value.start_offset && start < end && end <= value.end_offset
          ? { start, end }
          : { start: value.start_offset, end: value.end_offset };
      return {
        ...page,
        chunkId: value.chunk_id,
        filename: value.filename,
        displayRange,
      };
    }
  }
  throw new Error('The server returned an invalid citation.');
}

function parseEvent(value: unknown): AnswerEvent | { type: 'progress'; stage: ProgressStage } {
  if (typeof value === 'object' && value !== null && 'type' in value) {
    switch (value.type) {
      case 'progress': {
        const stage = 'stage' in value ? value.stage : undefined;
        const knownStage = progressStages.find((item) => item === stage);
        if (knownStage) {
          return { type: 'progress', stage: knownStage };
        }
        break;
      }
      case 'paragraph':
        if (
          'text' in value &&
          typeof value.text === 'string' &&
          value.text.trim() &&
          !value.text.includes('\0') &&
          'citations' in value &&
          Array.isArray(value.citations) &&
          value.citations.length > 0
        ) {
          return {
            type: 'paragraph',
            text: value.text,
            citations: value.citations.map(parseCitation),
          };
        }
        break;
      case 'done':
        if (
          'outcome' in value &&
          (value.outcome === 'answered' || value.outcome === 'insufficient_evidence')
        ) {
          return { type: 'done', outcome: value.outcome };
        }
        break;
      case 'error':
        if (
          'code' in value &&
          typeof value.code === 'string' &&
          'message' in value &&
          typeof value.message === 'string'
        ) {
          return { type: 'error', code: value.code };
        }
    }
  }
  throw new Error('The server returned an invalid answer event.');
}

export async function* askDocuments({
  question, scope, history, signal, onProgress,
}: {
  question: string;
  scope: DocumentScope;
  history: readonly HistoryTurn[];
  signal: AbortSignal;
  onProgress?: (stage: ProgressStage) => void;
}): AsyncGenerator<AnswerEvent> {
  const input = scope.kind === 'selected'
    ? { question, document_ids: scope.documents.map(({ document_id }) => document_id) }
    : { question };
  const { body, contextual } = conversationBody(input, history);
  const response = await fetch(`${documentsPath}/ask`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(onProgress ? { 'X-Answer-Progress': '1' } : {}),
    },
    body,
    signal,
  }).catch(() => {
    throw new DocumentApiError('Could not start an answer. Try again.', 0);
  });
  if (!response.ok) {
    if (response.status === 409) {
      const conflict: unknown = await response.json().catch(() => undefined);
      if (typeof conflict === 'object' && conflict !== null && 'code' in conflict && conflict.code === scopeUnavailableCode) {
        throw new DocumentScopeUnavailable();
      }
    }
    throw new DocumentApiError('Could not start an answer. Try again.', response.status);
  }
  let nextStage = contextual ? 0 : 1;
  let hasParagraph = false;
  for await (const record of readNdjson(response, signal)) {
    const event = parseEvent(record);
    if (event.type === 'progress') {
      if (!onProgress || hasParagraph || event.stage !== progressStages[nextStage]) throw new Error('Unexpected answer progress.');
      nextStage += 1;
      onProgress(event.stage);
      continue;
    }
    if (event.type === 'done' && (event.outcome === 'answered') !== hasParagraph) {
      throw new Error('The answer outcome did not match its paragraphs.');
    }
    if (event.type === 'error' && event.code === scopeUnavailableCode) {
      throw new DocumentScopeUnavailable();
    }
    yield event;
    if (event.type !== 'paragraph') return;
    hasParagraph = true;
  }
}
