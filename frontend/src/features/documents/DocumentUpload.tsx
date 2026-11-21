import { createSignal, onSettled, Show } from 'solid-js';

import {
  DocumentApiError,
  getExtractionUrl,
  getStatus,
  isDocumentId,
  uploadPdf,
} from './api';
import type { DocumentStatus } from './api';

const statusLabels = {
  pending: 'Pending',
  processing: 'Processing',
  completed: 'Completed',
  failed: 'Failed',
} satisfies Record<DocumentStatus['status'], string>;

const failureMessages: ReadonlyMap<string, string> = new Map([
  ['empty', 'The PDF is empty.'],
  ['non_pdf', 'The uploaded file must be a PDF.'],
  [
    'invalid',
    'The PDF is malformed or unreadable. Export a fresh copy and upload it again.',
  ],
  ['password_required', 'The PDF requires a password.'],
  ['upload_too_large', 'The PDF exceeds the upload size limit.'],
  [
    'too_many_pages',
    'The PDF exceeds the page limit. Split it and upload a smaller PDF.',
  ],
  [
    'output_too_large',
    'The extracted text exceeds the size limit. Upload a smaller PDF.',
  ],
  [
    'processing_interrupted',
    'Processing was interrupted repeatedly. Upload the PDF again.',
  ],
]);

export default function DocumentUpload() {
  const [document, setDocument] = createSignal<DocumentStatus>();
  const [uploading, setUploading] = createSignal(false);
  const [uploadError, setUploadError] = createSignal('');
  const [statusError, setStatusError] = createSignal('');
  let upload: AbortController | undefined;
  let monitor: AbortController | undefined;
  let pollTimer: ReturnType<typeof setTimeout> | undefined;

  function stopMonitoring() {
    monitor?.abort();
    clearTimeout(pollTimer);
  }

  async function poll(id: string, signal: AbortSignal) {
    try {
      const next = await getStatus(id, signal);
      if (signal.aborted) return;
      setDocument(next);
      setStatusError('');
      if (next.status === 'completed' || next.status === 'failed') return;
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof DocumentApiError && error.status === 404) {
        setStatusError('This document could not be found.');
        return;
      }
      setStatusError('Could not check processing status. Retrying…');
    }
    pollTimer = setTimeout(() => void poll(id, signal), 1500);
  }

  function startMonitoring(id: string) {
    stopMonitoring();
    monitor = new AbortController();
    void poll(id, monitor.signal);
  }

  onSettled(() => {
    const id = new URL(window.location.href).searchParams.get('document');
    if (id && isDocumentId(id)) startMonitoring(id);
    return () => {
      upload?.abort();
      stopMonitoring();
    };
  });

  async function submit(
    event: SubmitEvent & { currentTarget: HTMLFormElement },
  ) {
    event.preventDefault();
    if (upload) return;
    const form = event.currentTarget;
    const input = form.elements.namedItem('file');
    const file =
      input instanceof HTMLInputElement ? input.files?.[0] : undefined;
    if (!file) return;

    upload = new AbortController();
    const { signal } = upload;
    setUploading(true);
    setUploadError('');
    try {
      const accepted = await uploadPdf(file, signal);
      if (signal.aborted) return;
      setDocument(accepted);
      setStatusError('');
      const url = new URL(window.location.href);
      url.searchParams.set('document', accepted.document_id);
      window.history.replaceState(window.history.state, '', url);
      form.reset();
      startMonitoring(accepted.document_id);
    } catch (error) {
      if (!signal.aborted) {
        setUploadError(
          error instanceof DocumentApiError
            ? error.message
            : 'The upload could not be confirmed. Check your connection and try again.',
        );
      }
    } finally {
      upload = undefined;
      if (!signal.aborted) setUploading(false);
    }
  }

  return (
    <>
      <form
        class="mt-8 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm sm:p-8"
        aria-labelledby="upload-heading"
        onSubmit={submit}
      >
        <h2 id="upload-heading" class="text-xl font-semibold">
          Upload a PDF
        </h2>
        <label for="pdf-file" class="mt-5 block text-sm font-medium">
          PDF file
        </label>
        <input
          id="pdf-file"
          name="file"
          class="mt-2 block w-full rounded-lg border border-slate-300 p-2 text-sm file:mr-3 file:rounded-md file:border-0 file:bg-slate-100 file:px-3 file:py-2 file:font-semibold file:text-slate-800"
          type="file"
          accept=".pdf,application/pdf"
          required
        />
        <button
          class="mt-5 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white hover:bg-slate-700 disabled:opacity-50"
          type="submit"
          disabled={uploading()}
        >
          {uploading() ? 'Uploading…' : 'Upload PDF'}
        </button>
        <Show when={uploadError()}>
          <p role="alert" class="mt-4 text-sm text-red-700">
            {uploadError()}
          </p>
        </Show>
      </form>

      <div aria-live="polite">
        <Show when={document()}>
          {(current) => (
            <section
              class="mt-5 rounded-2xl border border-slate-200 bg-white p-6 sm:p-8"
              aria-label="Processing status"
            >
              <p class="text-sm font-semibold text-slate-600">
                {statusLabels[current().status]}
              </p>
              <h2 class="mt-1 break-words text-lg font-semibold">
                {current().filename || 'Uploaded PDF'}
              </h2>
              <DocumentOutcome document={current()} />
            </section>
          )}
        </Show>
        <Show when={statusError()}>
          <p class="mt-4 text-sm text-red-700">{statusError()}</p>
        </Show>
      </div>
    </>
  );
}

function DocumentOutcome(props: { document: DocumentStatus }) {
  function description() {
    const document = props.document;
    switch (document.status) {
      case 'pending':
        return document.attempts
          ? 'Waiting to retry.'
          : 'Waiting for a worker.';
      case 'processing':
        return 'Extracting text and page references.';
      case 'completed':
        return `${document.page_count} ${document.page_count === 1 ? 'page' : 'pages'} extracted`;
      case 'failed':
        return (
          failureMessages.get(document.error_code) ??
          'Processing failed after several attempts. Upload the PDF again to retry.'
        );
    }
  }

  return (
    <>
      <p class="mt-2 text-sm text-slate-700">{description()}</p>
      <Show when={props.document.status === 'completed'}>
        <a
          class="mt-4 inline-block text-sm font-semibold text-sky-800 underline"
          href={getExtractionUrl(props.document.document_id)}
        >
          Open extraction JSON
        </a>
      </Show>
    </>
  );
}
