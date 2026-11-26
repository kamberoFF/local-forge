import { createMemo, Show } from 'solid-js';

import { paths } from '../../router';
import { readinessLabel } from './search-readiness';
import { formatUploadSize, useUploads } from './upload-context';

function progressText(loaded: number, total: number | null): string {
  if (total !== null && total > 0) {
    const percent = Math.min(100, Math.round((loaded / total) * 100));
    return `${formatUploadSize(loaded)} of ${formatUploadSize(total)} (${percent}%)`;
  }
  return `${formatUploadSize(loaded)} sent`;
}

function selectedFile(event: Event & { currentTarget: HTMLInputElement }) {
  const file = event.currentTarget.files?.[0];
  event.currentTarget.value = '';
  return file;
}

export default function UploadStatus() {
  const uploads = useUploads();
  const phase = uploads.phase;
  const sending = createMemo(() => {
    const current = phase();
    return current.kind === 'sending' ? current : undefined;
  });
  const confirming = createMemo(() => {
    const current = phase();
    return current.kind === 'confirming' ? current : undefined;
  });
  const accepted = createMemo(() => {
    const current = phase();
    return current.kind === 'accepted' ? current : undefined;
  });
  const recovery = createMemo(() => {
    const current = phase();
    return current.kind === 'unconfirmed' || current.kind === 'conflicted' ? current : undefined;
  });
  const checking = createMemo(() => {
    const current = phase();
    return current.kind === 'checking' ? current : undefined;
  });
  const rejected = createMemo(() => {
    const current = phase();
    return current.kind === 'rejected' ? current : undefined;
  });
  const matchesSaved = createMemo(() => {
    const file = uploads.selection();
    const saved = recovery()?.attempt;
    return file !== undefined && saved !== undefined &&
      file.name === saved.filename && file.size === saved.byteSize;
  });
  const active = createMemo(() =>
    uploads.selection() !== undefined ||
    uploads.limitsError() ||
    phase().kind !== 'idle'
  );

  return (
    <div aria-live="polite">
      <Show when={active()}>
        <section
          class="border-b border-slate-200 bg-white px-4 py-3 text-sm text-slate-700"
          aria-label="Upload status"
        >
          <div class="mx-auto max-w-2xl space-y-2">
            <Show when={uploads.selection()}>
              {(file) => (
                <p class="break-words">
                  Selected: <strong>{file().name}</strong> ({formatUploadSize(file().size)}).
                  <Show when={uploads.limits()}>
                    {(limits) => (
                      <>
                        {' '}Maximum {formatUploadSize(limits().max_upload_bytes)} and{' '}
                        {limits().max_pages.toLocaleString()} pages per PDF.
                      </>
                    )}
                  </Show>
                </p>
              )}
            </Show>

            <Show when={uploads.limitsError()}>
              <p class="text-red-700">
                Could not load upload limits.{' '}
                <button
                  type="button"
                  class="font-semibold underline"
                  onClick={uploads.retryLimits}
                >
                  Retry limits
                </button>
              </p>
            </Show>

            <Show when={sending()}>
              {(state) => (
                <div>
                  <p class="break-words">
                    Uploading <strong>{state().attempt.filename}</strong> —{' '}
                    {progressText(state().progress.loaded, state().progress.total)}
                  </p>
                  <Show
                    when={state().progress.total !== null}
                    fallback={<progress aria-label="PDF transfer" class="mt-1 h-2 w-full" />}
                  >
                    <progress
                      aria-label="PDF transfer"
                      class="mt-1 h-2 w-full"
                      value={state().progress.loaded}
                      max={state().progress.total ?? undefined}
                    />
                  </Show>
                </div>
              )}
            </Show>

            <Show when={confirming()}>
              {(state) => (
                <p class="break-words">
                  <strong>Waiting for confirmation</strong> — {state().attempt.filename}
                </p>
              )}
            </Show>

            <Show when={checking()}>
              <p>Checking upload status…</p>
            </Show>

            <Show when={recovery()}>
              {(state) => (
                <div class="space-y-2">
                  <p class="break-words">
                    <strong>{state().kind === 'conflicted' ? 'Retry rejected' : 'Unconfirmed'}</strong>
                    {' '}— {state().attempt.filename} (
                    {formatUploadSize(state().attempt.byteSize)}). {state().message}
                  </p>
                  <div class="flex flex-wrap items-center gap-3">
                    <button
                      type="button"
                      class="rounded-lg border border-slate-300 px-3 py-1.5 font-semibold hover:bg-slate-50"
                      onClick={uploads.checkStatus}
                    >
                      Check status
                    </button>
                    <label class="font-semibold">
                      Choose the same PDF to retry
                      <input
                        class="mt-1 block w-full font-normal"
                        type="file"
                        accept=".pdf,application/pdf"
                        onChange={(event) => {
                          const file = selectedFile(event);
                          if (file !== undefined) uploads.selectFile(file);
                        }}
                      />
                    </label>
                    <Show when={matchesSaved()}>
                      <button
                        type="button"
                        disabled={uploads.limits() === undefined}
                        class="rounded-lg bg-slate-900 px-3 py-1.5 font-semibold text-white hover:bg-slate-700"
                        onClick={() => uploads.start()}
                      >
                        Retry upload
                      </button>
                    </Show>
                    <button
                      type="button"
                      class="font-semibold underline"
                      onClick={uploads.dismiss}
                    >
                      Discard upload recovery
                    </button>
                  </div>
                </div>
              )}
            </Show>

            <Show when={rejected()}>
              {(state) => (
                <div class="space-y-2">
                  <p role="alert" class="break-words text-red-700">
                    {state().message} {state().filename} was not accepted.
                  </p>
                  <div class="flex flex-wrap items-center gap-3">
                    <a
                      class="font-semibold text-sky-800 underline"
                      href={`${paths()}#upload-heading`}
                    >
                      Choose another PDF
                    </a>
                    <button
                      type="button"
                      class="font-semibold underline"
                      onClick={uploads.dismiss}
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              )}
            </Show>

            <Show when={accepted()}>
              {(state) => (
                <div class="space-y-1">
                  <p class="break-words">
                    Uploaded{' '}
                    <a
                      class="font-semibold text-sky-800 underline"
                      href={`${paths()}?document=${state().documentId}`}
                    >
                      {state().filename || 'PDF'}
                    </a>
                    <Show when={uploads.acceptedReadiness()}>
                      {(document) => <> · {readinessLabel(document())}</>}
                    </Show>
                    <Show when={uploads.readinessError()}>
                      {' '}· Last known readiness is stale.
                    </Show>
                    <Show when={uploads.readinessUnavailable()}>
                      {' '}· This document is no longer available.
                    </Show>
                  </p>
                  <Show when={uploads.readinessError() || uploads.readinessUnavailable()}>
                    <button
                      type="button"
                      class="font-semibold text-sky-800 underline"
                      onClick={uploads.checkReadiness}
                    >
                      Retry readiness
                    </button>
                  </Show>
                  <Show when={!uploads.acceptedReadiness() && !uploads.readinessUnavailable()}>
                    <p>Checking preparation…</p>
                  </Show>
                  <button
                    type="button"
                    class="font-semibold underline"
                    onClick={uploads.dismiss}
                  >
                    Dismiss
                  </button>
                </div>
              )}
            </Show>
          </div>
        </section>
      </Show>
    </div>
  );
}
