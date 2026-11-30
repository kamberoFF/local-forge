import { createEffect, Show } from 'solid-js';

import { actionClass, dialogClass, fileInputClass, primaryActionClass, quietActionClass } from './DocumentControls';
import { useDocumentWorkspace } from './document-workspace';
import { formatUploadSize, useUploads } from './upload-context';

export default function UploadDialog() {
  const workspace = useDocumentWorkspace();
  const uploads = useUploads();
  const replacement = () => workspace.uploadRequest()?.replacement;
  const recovery = () => {
    const kind = uploads.phase().kind;
    return kind === 'unconfirmed' || kind === 'conflicted';
  };
  const rejected = () => {
    const phase = uploads.phase();
    return phase.kind === 'rejected' ? phase.message : undefined;
  };
  let dialog: HTMLDialogElement | undefined;
  let closeButton: HTMLButtonElement | undefined;
  let fileInput: HTMLInputElement | undefined;
  let trigger: HTMLElement | undefined;

  createEffect(workspace.uploadRequest, (request) => {
    if (!request || !dialog || dialog.open) return;
    trigger = window.document.activeElement instanceof HTMLElement ? window.document.activeElement : undefined;
    if (fileInput) fileInput.value = '';
    dialog.showModal();
    closeButton?.focus();
  });

  function close() {
    if (dialog?.open) dialog.close();
    trigger?.focus();
  }

  function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }) {
    event.preventDefault();
    if (uploads.busy()) return;
    const file = fileInput?.files?.[0];
    if (!file || !uploads.start(file)) return;
    event.currentTarget.reset();
    close();
    workspace.openActivity('upload');
  }

  return (
    <dialog ref={dialog} aria-labelledby="upload-heading" class={dialogClass}
      onCancel={(event) => { event.preventDefault(); close(); }}>
      <div class="flex items-center justify-between gap-3">
        <h2 id="upload-heading" class="text-xl font-semibold tracking-tight">
          {replacement() === 'unlocked' ? 'Upload unlocked PDF'
            : replacement() === 'replacement' ? 'Upload replacement PDF' : 'Upload a PDF'}
        </h2>
        <button ref={closeButton} type="button" class={quietActionClass} onClick={close}>Close</button>
      </div>
      <Show when={replacement() === 'unlocked'}>
        <p class="mt-2 text-sm text-muted">Choose a saved copy that opens without a password.</p>
      </Show>
      <Show when={uploads.busy() || recovery()} fallback={
        <form class="mt-4 space-y-3" aria-labelledby="upload-heading" onSubmit={submit}>
          <div>
            <label for="pdf-file" class="mb-1.5 block text-sm font-semibold">PDF file</label>
            <input id="pdf-file" name="file" ref={fileInput} class={fileInputClass} type="file"
              accept=".pdf,application/pdf" aria-describedby={uploads.limits() ? 'pdf-upload-limits' : undefined}
              onChange={(event) => { uploads.selectFile(event.currentTarget.files?.[0]); }} required />
          </div>
          <Show when={uploads.limits()}>
            {(limits) => (
              <p id="pdf-upload-limits" class="text-sm text-muted">
                Maximum {formatUploadSize(limits().max_upload_bytes)} and {limits().max_pages.toLocaleString()} pages per PDF.
              </p>
            )}
          </Show>
          <Show when={uploads.limitsError()}>
            <p class="text-sm text-danger">Could not load upload limits.</p>
            <button type="button" class={actionClass} onClick={uploads.retryLimits}>Retry limits</button>
          </Show>
          <Show when={rejected()}>
            {(message) => <p role="alert" class="text-sm text-danger">{message()}</p>}
          </Show>
          <button type="submit" class={primaryActionClass} disabled={!uploads.limits()}>Upload PDF</button>
        </form>
      }>
        <p class="mt-2 text-sm text-muted">
          {recovery() ? 'Check or retry the current upload before starting another.' : 'An upload is already in progress.'}
        </p>
        <button type="button" class={`${actionClass} mt-3`} onClick={() => { close(); workspace.openActivity('upload'); }}>
          Open Activity
        </button>
      </Show>
    </dialog>
  );
}
