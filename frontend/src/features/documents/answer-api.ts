import { DocumentApiError, documentsPath, isDocumentId, parseDocumentPage } from './api';
import type { DocumentPageReference } from './api';
import { readNdjson } from '../../ndjson';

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
  | { type: 'error' };

type ProgressStage = 'retrieving' | 'preparing';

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
      case 'progress':
        if ('stage' in value && (value.stage === 'retrieving' || value.stage === 'preparing')) {
          return { type: 'progress', stage: value.stage };
        }
        break;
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
          return { type: 'error' };
        }
    }
  }
  throw new Error('The server returned an invalid answer event.');
}

export async function* askDocuments(
  question: string,
  signal: AbortSignal,
  onProgress?: (stage: ProgressStage) => void,
): AsyncGenerator<AnswerEvent> {
  const response = await fetch(`${documentsPath}/ask`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(onProgress ? { 'X-Answer-Progress': '1' } : {}),
    },
    body: JSON.stringify({ question }),
    signal,
  }).catch(() => {
    throw new DocumentApiError('Could not start an answer. Try again.', 0);
  });
  if (!response.ok) {
    throw new DocumentApiError('Could not start an answer. Try again.', response.status);
  }
  let progress: ProgressStage | undefined;
  let hasParagraph = false;
  for await (const record of readNdjson(response, signal)) {
    const event = parseEvent(record);
    if (event.type === 'progress') {
      const expected = progress === undefined ? 'retrieving' : progress === 'retrieving' ? 'preparing' : undefined;
      if (!onProgress || hasParagraph || event.stage !== expected) throw new Error('Unexpected answer progress.');
      progress = event.stage;
      onProgress(progress);
      continue;
    }
    if (event.type === 'done' && (event.outcome === 'answered') !== hasParagraph) {
      throw new Error('The answer outcome did not match its paragraphs.');
    }
    yield event;
    if (event.type !== 'paragraph') return;
    hasParagraph = true;
  }
}
