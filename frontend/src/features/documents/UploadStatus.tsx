import { createMemo, Show } from 'solid-js';

import { actionClass, fileInputClass, primaryActionClass, quietActionClass, RecoveryActions } from './DocumentControls';
import { DOCUMENT_UNAVAILABLE, documentHref, useDocumentWorkspace } from './document-workspace';
import { processingDescription } from './search-readiness';
import { formatUploadSize, useUploads } from './upload-context';
import type { UploadPhase } from './upload-context';

export function uploadFilename(phase: UploadPhase) {
  if ('attempt' in phase) return phase.attempt.filename;
  return 'filename' in phase ? phase.filename || 'Uploaded PDF' : undefined;
}

export function uploadLabel(phase: UploadPhase) {
  switch (phase.kind) {
    case 'idle': return '';
    case 'sending': return 'Uploading';
    case 'confirming': return 'Waiting for confirmation';
    case 'checking': return 'Checking upload status…';
    case 'unconfirmed': return 'Upload unconfirmed';
    case 'conflicted': return 'Retry rejected';
    case 'accepted': return 'Upload confirmed';
    case 'rejected': return 'Upload rejected';
  }
}

export function uploadTone(phase: UploadPhase) {
  switch (phase.kind) {
    case 'accepted': return 'ready';
    case 'conflicted':
    case 'rejected':
    case 'unconfirmed': return 'issue';
    default: return 'working';
  }
}

function progressText(loaded: number, total: number | null): string {
  if (total !== null && total > 0) {
    const percent = Math.min(100, Math.round((loaded / total) * 100));
    return `${formatUploadSize(loaded)} of ${formatUploadSize(total)} (${percent}%)`;
  }
  return `${formatUploadSize(loaded)} sent`;
}

export default function UploadStatus(props: { close: () => void; onDismiss: () => void }) {
  const uploads = useUploads();
  const workspace = useDocumentWorkspace();
  const sending = () => {
    const phase = uploads.phase();
    return phase.kind === 'sending' ? phase : undefined;
  };
  const recovering = () => {
    const phase = uploads.phase();
    return phase.kind === 'unconfirmed' || phase.kind === 'conflicted' ? phase : undefined;
  };
  const accepted = () => {
    const phase = uploads.phase();
    return phase.kind === 'accepted' ? phase : undefined;
  };
  const rejected = () => {
    const phase = uploads.phase();
    return phase.kind === 'rejected' ? phase : undefined;
  };
  const detail = () => {
    const current = accepted();
    return current ? workspace.details().get(current.documentId) : undefined;
  };
  const matchesSaved = createMemo(() => {
    const file = uploads.selection();
    const saved = recovering()?.attempt;
    return file !== undefined && saved !== undefined &&
      file.name === saved.filename && file.size === saved.byteSize;
  });

  return (
    <section aria-label="Upload status" class="space-y-3 text-sm text-muted" aria-live="polite">
      <Show when={sending()}>
        {(state) => (
          <div>
            <p>{progressText(state().progress.loaded, state().progress.total)}</p>
            <Show when={state().progress.total !== null} fallback={<progress aria-label="PDF transfer" class="mt-1 h-2 w-full" />}>
              <progress aria-label="PDF transfer" class="mt-1 h-2 w-full" value={state().progress.loaded} max={state().progress.total ?? undefined} />
            </Show>
          </div>
        )}
      </Show>
      <Show when={uploads.phase().kind === 'confirming'}>
        <p>The transfer is complete. Waiting for the server to confirm receipt.</p>
      </Show>
      <Show when={recovering()}>
        {(phase) => (
          <>
            <p>{phase().message}</p>
            <div class="flex flex-wrap gap-2">
              <button type="button" class={primaryActionClass} onClick={uploads.checkStatus}>Check status</button>
              <button type="button" class={quietActionClass} onClick={() => props.onDismiss()}>Discard upload recovery</button>
            </div>
            <label class="block font-semibold">
              Choose the same PDF to retry
              <input class={`${fileInputClass} mt-1.5 font-normal`} type="file" accept=".pdf,application/pdf"
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0];
                  if (file) uploads.selectFile(file);
                }} />
            </label>
            <Show when={uploads.selection() && !matchesSaved()}>
              <p class="text-danger">Choose the original PDF with the same filename and size.</p>
            </Show>
            <Show when={uploads.limitsError()}>
              <p class="text-danger">Could not load upload limits.</p>
              <button type="button" class={actionClass} onClick={uploads.retryLimits}>Retry limits</button>
            </Show>
            <Show when={matchesSaved()}>
              <button type="button" disabled={!uploads.limits()} class={actionClass} onClick={() => uploads.start()}>
                Retry upload
              </button>
            </Show>
          </>
        )}
      </Show>
      <Show when={rejected()}>
        {(state) => (
          <>
            <p role="alert" class="text-danger">{state().message} The server did not accept the upload.</p>
            <div class="flex flex-wrap gap-2">
              <button type="button" class={primaryActionClass} onClick={() => { props.close(); workspace.openUpload(); }}>Choose another PDF</button>
              <button type="button" class={quietActionClass} onClick={() => props.onDismiss()}>Dismiss</button>
            </div>
          </>
        )}
      </Show>
      <Show when={accepted()}>
        {(state) => (
          <>
            <p>Upload confirmed.</p>
            <Show when={detail()?.status && detail()?.statusError !== DOCUMENT_UNAVAILABLE && detail()?.status}>
              {(document) => (
                <>
                  <p>{processingDescription(document())}</p>
                  <RecoveryActions document={document()} beforeUpload={props.close} />
                </>
              )}
            </Show>
            <Show when={detail()?.statusError}>
              <p class="text-danger">{detail()?.statusError}</p>
            </Show>
            <Show when={!detail()?.status && !detail()?.statusError}><p>Checking preparation…</p></Show>
            <div class="flex flex-wrap gap-2">
              <Show when={detail()?.statusError !== DOCUMENT_UNAVAILABLE}>
                <a class={actionClass} href={documentHref(state().documentId)} onClick={props.close}>View document</a>
              </Show>
              <Show when={detail()?.statusError || detail()?.status?.status === 'pending' || detail()?.status?.status === 'processing'}>
                <button type="button" class={actionClass} onClick={() => workspace.checkStatus(state().documentId, true)}>Retry readiness</button>
              </Show>
              <button type="button" class={quietActionClass} onClick={() => props.onDismiss()}>Dismiss</button>
            </div>
          </>
        )}
      </Show>
    </section>
  );
}
