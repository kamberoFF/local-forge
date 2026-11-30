import { Show } from 'solid-js';

import type { DocumentStatus, DocumentSummary } from './api';
import { useDocumentWorkspace } from './document-workspace';
import type { Replacement } from './document-workspace';
import { readinessClasses, readinessLabel, readinessTone } from './search-readiness';

export const actionClass = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-control bg-panel px-3.5 py-2 text-sm font-medium text-ink hover:bg-subtle disabled:opacity-50 pointer-coarse:min-h-11';
export const primaryActionClass = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-accent px-3.5 py-2 text-sm font-semibold text-on-accent hover:bg-accent-hover disabled:opacity-50 pointer-coarse:min-h-11';
export const quietActionClass = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg px-2.5 py-2 text-sm font-semibold text-ink hover:bg-subtle disabled:opacity-50 pointer-coarse:min-h-11';
export const dialogClass = 'm-auto w-[calc(100%-2rem)] max-w-md rounded-2xl border border-line bg-panel p-5 text-ink shadow-xl backdrop:bg-scrim sm:p-6';
export const fileInputClass = 'block w-full rounded-lg border border-control p-2 text-sm file:mr-3 file:rounded-md file:border-0 file:bg-subtle file:px-3 file:py-2 file:font-semibold file:text-ink';

export function ReadinessBadge(props: { document: DocumentSummary; stale?: boolean }) {
  return (
    <span class={`inline-flex w-fit items-center rounded-full px-2.5 py-1 text-xs font-semibold ${readinessClasses[readinessTone(props.document)]}`}>
      {readinessLabel(props.document)}{props.stale ? ' · Stale' : ''}
    </span>
  );
}

export function RecoveryActions(props: { document: DocumentStatus; beforeUpload?: () => void }) {
  const workspace = useDocumentWorkspace();
  const detail = () => workspace.details().get(props.document.document_id);
  const extraction = () => {
    const current = props.document;
    return current.status === 'failed' ? current : undefined;
  };
  const index = () => {
    const current = props.document;
    return current.status === 'completed' && current.index?.status === 'failed'
      ? { document_id: current.document_id, failure_token: current.index.failure_token }
      : undefined;
  };
  const replacement = (): Replacement | undefined => {
    const current = props.document;
    if (current.status === 'failed') return current.error_code === 'password_required' ? 'unlocked' : 'replacement';
    if (current.status === 'completed' && (!current.index || current.index.status === 'no_text')) return 'replacement';
  };
  const originalUnavailable = () => extraction()?.error_code === 'password_required';

  return (
    <div class="space-y-2">
      <Show when={extraction() && !originalUnavailable() && !extraction()?.failure_notification_confirmed}>
        <p class="text-sm text-muted">Waiting for the failure notification to be confirmed.</p>
      </Show>
      <Show when={extraction()?.error_code === 'invalid'}>
        <p class="text-sm text-muted">Replaying this PDF will likely fail again.</p>
      </Show>
      <Show when={originalUnavailable()}>
        <p class="text-sm text-muted">Save an unlocked copy of the PDF, then upload it as a replacement.</p>
      </Show>
      <div class="flex flex-wrap gap-2 empty:hidden">
        <Show when={index()}>
          {(failed) => (
            <button type="button" class={primaryActionClass}
              disabled={detail()?.recovery === 'submitting' || detail()?.checking || Boolean(detail()?.statusError)}
              onClick={() => void workspace.recover({ kind: 'indexing', failure: failed() })}>
              {detail()?.recovery === 'submitting' ? 'Submitting retry…' : 'Retry indexing'}
            </button>
          )}
        </Show>
        <Show when={extraction() && !originalUnavailable() && !extraction()?.failure_notification_confirmed}>
          <button class={actionClass} type="button" onClick={() => workspace.checkStatus(props.document.document_id, true)}>
            Check status again
          </button>
        </Show>
        <Show when={!originalUnavailable() && extraction()?.failure_notification_confirmed && extraction()}>
          {(failed) => (
            <button type="button" class={primaryActionClass}
              disabled={detail()?.recovery === 'submitting' || detail()?.checking || Boolean(detail()?.statusError)}
              onClick={() => void workspace.recover({ kind: 'extraction', failure: failed() })}>
              {detail()?.recovery === 'submitting' ? 'Submitting replay…' : 'Replay extraction'}
            </button>
          )}
        </Show>
        <Show when={replacement()}>
          {(kind) => (
            <button type="button" class={kind() === 'unlocked' ? primaryActionClass : actionClass}
              aria-haspopup="dialog"
              onClick={() => {
                props.beforeUpload?.();
                workspace.openUpload(kind());
              }}>
              {kind() === 'unlocked' ? 'Upload unlocked PDF' : 'Upload a replacement PDF'}
            </button>
          )}
        </Show>
      </div>
      <Show when={detail()?.recovery === 'error'}>
        <p role="alert" class="text-sm text-danger">
          {index() ? 'Could not retry indexing. Try again.' : 'Could not replay extraction. Try again.'}
        </p>
      </Show>
    </div>
  );
}
