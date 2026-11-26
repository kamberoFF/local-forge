import type { DocumentIndex, DocumentSummary } from './api';

const indexFeedback = {
  pending: { label: 'Queued for indexing', description: 'Waiting for the index worker.' },
  processing: {
    label: 'Preparing for search',
    description: 'Building searchable passages from the extracted text.',
  },
  failed: {
    label: 'Indexing failed',
    description: 'Search preparation failed. Retry indexing to use the saved extraction.',
  },
  ready: { label: 'Ready for questions', description: undefined },
  no_text: {
    label: 'No searchable text',
    description: 'Upload a PDF with extractable text to ask questions about it.',
  },
} satisfies Record<DocumentIndex['status'], { label: string; description: string | undefined }>;

export function getIndexFeedback(index: DocumentIndex | null) {
  if (!index) return {
    label: 'Index unavailable',
    description: 'The saved extraction has no usable index. Upload the PDF again to start search preparation.',
  };
  if (index.status === 'pending' && index.attempts) return {
    label: 'Queued for indexing · Waiting to retry',
    description: 'The index worker will retry automatically.',
  };
  return indexFeedback[index.status];
}

export function isPreparing(document: DocumentSummary) {
  return document.status === 'pending' || document.status === 'processing' ||
    (document.status === 'completed' &&
      (document.index?.status === 'pending' || document.index?.status === 'processing'));
}

export function readinessLabel(document: DocumentSummary): string {
  switch (document.status) {
    case 'pending':
      return document.attempts ? 'Queued for extraction · Waiting to retry' : 'Queued for extraction';
    case 'processing':
      return 'Extracting text';
    case 'failed':
      return 'Extraction failed';
    case 'completed':
      return getIndexFeedback(document.index).label;
  }
}
