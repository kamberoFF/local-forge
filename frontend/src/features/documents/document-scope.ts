import type { DocumentSummary } from './api';

export type ScopeDocument = Pick<DocumentSummary, 'document_id' | 'filename'>;

export type DocumentScope =
  | { kind: 'all' }
  | { kind: 'selected'; documents: readonly [ScopeDocument, ...ScopeDocument[]] };

export const allIndexedPdfs: DocumentScope = { kind: 'all' };
export const maxSelectedPdfs = 20;

export function documentName(document: ScopeDocument) {
  return document.filename || 'Uploaded PDF';
}

export function scopeLabel(scope: DocumentScope) {
  if (scope.kind === 'all') return 'All indexed PDFs';
  const count = scope.documents.length;
  return count === 1 ? '1 selected PDF' : `${count} selected PDFs`;
}

export function scopeFilenames(scope: DocumentScope) {
  return scope.kind === 'selected' ? scope.documents.map(documentName).join(', ') : '';
}

export function sameScope(left: DocumentScope, right: DocumentScope) {
  if (left.kind === 'all' || right.kind === 'all') return left.kind === right.kind;
  if (left.documents.length !== right.documents.length) return false;
  const ids = new Set(left.documents.map(({ document_id }) => document_id));
  return right.documents.every(({ document_id }) => ids.has(document_id));
}
