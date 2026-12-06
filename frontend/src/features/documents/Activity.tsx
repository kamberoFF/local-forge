import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';

import DialogCloseButton from '../../DialogCloseButton';
import type { DocumentSummary } from './api';
import { actionClass, dialogClass, quietActionClass, ReadinessBadge, RecoveryActions } from './DocumentControls';
import { DOCUMENT_UNAVAILABLE, documentHref, useDocumentWorkspace } from './document-workspace';
import { extractionErrorCode, isPreparing, processingAttempts, processingDescription, processingStage, readinessClasses, readinessLabel, readinessTone } from './search-readiness';
import UploadStatus, { uploadFilename, uploadLabel, uploadTone } from './UploadStatus';
import { useUploads } from './upload-context';

type Entry = { id: string; document?: DocumentSummary; filename?: string | null; stale?: boolean };

export default function Activity() {
  const workspace = useDocumentWorkspace();
  const uploads = useUploads();
  const [selected, setSelected] = createSignal<string>();
  const [investigated, setInvestigated] = createSignal(new Set<string>());
  const [copyResult, setCopyResult] = createSignal('');
  const uploadActive = () => uploads.phase().kind !== 'idle';
  const uploadDocumentId = () => {
    const phase = uploads.phase();
    return phase.kind === 'accepted' ? phase.documentId : undefined;
  };
  const entries = createMemo(() => {
    const byId = new Map<string, Entry>();
    const details = workspace.details();
    const stale = workspace.collectionRefreshError();
    for (const document of workspace.page().items) {
      if (document.document_id === uploadDocumentId()) continue;
      const detail = details.get(document.document_id);
      if (readinessTone(document) !== 'ready' || detail?.statusError || stale || investigated().has(document.document_id)) {
        byId.set(document.document_id, { id: document.document_id, document, stale: stale || Boolean(detail?.statusError) });
      }
    }
    for (const [id, detail] of details) {
      if (byId.has(id) || id === uploadDocumentId()) continue;
      if (detail.statusError || detail.recovery || (detail.status && (readinessTone(detail.status) !== 'ready' || investigated().has(id)))) {
        byId.set(id, { id, document: detail.status, filename: detail.filename, stale: Boolean(detail.statusError) });
      }
    }
    return [...byId.values()];
  }, { equals: (left, right) => left.length === right.length && left.every((item, i) =>
    item.id === right[i].id && item.document === right[i].document && item.filename === right[i].filename && item.stale === right[i].stale,
  ) });
  const detail = () => {
    const id = selected();
    return id ? workspace.details().get(id) : undefined;
  };
  const row = () => entries().find((entry) => entry.id === selected());
  const document = () => detail()?.status ?? row()?.document;
  const uploadedDetail = () => {
    const id = uploadDocumentId();
    return id ? workspace.details().get(id) : undefined;
  };
  const uploadReadiness = () => uploadedDetail()?.status;
  const checkedAt = () => selected() === 'upload'
    ? uploadedDetail()?.checkedAt ?? uploads.checkedAt() : detail()?.checkedAt;
  const attempts = () => {
    if (selected() === 'upload' && !uploadReadiness()) return uploads.attemptsObserved();
    const status = selected() === 'upload' ? uploadReadiness() : document();
    return status ? processingAttempts(status) : undefined;
  };
  const observedAttempts = () => selected() === 'upload' && !uploadReadiness();
  const status = () => {
    if (selected() === 'upload') {
      const current = uploadReadiness();
      if (uploadedDetail()?.statusError === DOCUMENT_UNAVAILABLE) return 'Document unavailable';
      return current ? readinessLabel(current) : uploadLabel(uploads.phase());
    }
    const current = document();
    if (detail()?.statusError === DOCUMENT_UNAVAILABLE) return 'Document unavailable';
    if (current) return readinessLabel(current);
    return detail()?.statusError ? 'Status unavailable' : 'Checking processing status…';
  };
  const stage = () => {
    const current = selected() === 'upload' ? uploadReadiness() : document();
    return current ? processingStage(current) : selected() === 'upload' ? 'Upload' : 'Status check';
  };
  const name = () => selected() === 'upload' ? uploadFilename(uploads.phase())
    : document()?.filename || detail()?.filename || (document() ? 'Uploaded PDF' : 'Saved document');
  const canCopyDiagnostics = () => {
    if (selected() === 'upload') {
      const readiness = uploadReadiness();
      const id = uploadDocumentId();
      return uploadTone(uploads.phase()) === 'issue' ||
        Boolean(readiness && readinessTone(readiness) === 'issue') ||
        Boolean(id && workspace.details().get(id)?.statusError);
    }
    const current = document();
    return Boolean(detail()?.statusError || (current && readinessTone(current) === 'issue'));
  };
  const canCheck = () => {
    const current = document();
    return detail()?.statusError || !detail()?.status || (current && isPreparing(current));
  };
  const hasAttention = () => workspace.collectionError() || workspace.collectionRefreshError() ||
    uploads.phase().kind !== 'idle' && uploadTone(uploads.phase()) === 'issue' ||
    entries().some((entry) => entry.stale || !entry.document || readinessTone(entry.document) === 'issue');
  const hasBackgroundWork = () => uploadActive() || entries().length > 0 || hasAttention();
  let dialog: HTMLDialogElement | undefined;
  let trigger: HTMLButtonElement | undefined;
  let closeButton: HTMLButtonElement | undefined;
  let backButton: HTMLButtonElement | undefined;
  let opener: HTMLElement | undefined;

  createEffect(workspace.activityRequest, (request) => {
    if (!request || !dialog) return;
    setSelected(request.documentId);
    setCopyResult('');
    if (!dialog.open) {
      opener = window.document.activeElement instanceof HTMLElement ? window.document.activeElement : undefined;
      dialog.showModal();
    }
    closeButton?.focus();
  });

  createEffect(selected, (id, previous) => {
    if (!dialog?.open) return;
    if (id) backButton?.focus();
    if (!id && previous) {
      const previousRow = dialog.querySelector<HTMLElement>(`[data-activity-id="${previous}"]`);
      (previousRow ?? closeButton)?.focus();
    }
  });

  function close() {
    if (!dialog?.open) return;
    dialog.close();
    (opener?.isConnected && !dialog.contains(opener) ? opener : trigger)?.focus();
    setSelected(undefined);
  }

  function showRecord(id: string) {
    setSelected(id);
    setCopyResult('');
    if (id !== 'upload') {
      setInvestigated((previous) => previous.has(id) ? previous : new Set(previous).add(id));
      workspace.checkStatus(id, true);
    }
  }

  async function copyDiagnostics() {
    const id = selected();
    if (!id) return;
    const phase = uploads.phase();
    const upload = id === 'upload';
    const filename = (name() ?? 'Uploaded PDF').replace(/\s+/gu, ' ').trim();
    const diagnostics = [`File: ${filename}`, `Stage: ${stage()}`, `Status: ${status()}`];
    const count = attempts();
    if (count !== undefined) diagnostics.push(`${observedAttempts() ? 'Attempts observed in this page' : 'Attempts'}: ${count}`);
    const checked = checkedAt();
    if (checked) diagnostics.push(`Last checked here: ${checked.toISOString()}`);
    if (!upload) {
      diagnostics.push(`Document ID: ${id}`);
      const current = document();
      const error = current && extractionErrorCode(current);
      if (error) diagnostics.push(`Extraction error: ${error}`);
    }
    if (upload && 'attempt' in phase) diagnostics.push(`Upload ID: ${phase.attempt.uploadId}`);
    if (upload && phase.kind === 'accepted') {
      diagnostics.push(`Document ID: ${phase.documentId}`);
      const current = uploadReadiness();
      if (current) {
        const error = extractionErrorCode(current);
        if (error) diagnostics.push(`Extraction error: ${error}`);
      }
    }
    try {
      await navigator.clipboard.writeText(diagnostics.join('\n'));
      if (selected() === id) setCopyResult('Diagnostic details copied.');
    } catch {
      if (selected() === id) setCopyResult('Could not copy diagnostic details.');
    }
  }

  return (
    <>
      <button type="button" ref={trigger} class={quietActionClass} aria-haspopup="dialog" aria-controls="workspace-activity"
        onClick={() => workspace.openActivity()}>
        <span class="relative">
          <svg aria-hidden="true" class="size-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 12h4l3-7 4 14 3-7h4" />
          </svg>
          <Show when={hasBackgroundWork()}>
            <span aria-hidden="true" class={['absolute -top-0.5 -right-1 size-2 rounded-full border border-panel', { 'bg-danger': hasAttention(), 'bg-accent': !hasAttention() }]} />
          </Show>
        </span>
        <span class="sr-only sm:not-sr-only">Activity</span>
      </button>
      <p role="status" class="sr-only">
        {uploadActive() ? `${uploadFilename(uploads.phase())}. ${uploadLabel(uploads.phase())}.` : ''}
      </p>
      <dialog id="workspace-activity" ref={dialog} aria-labelledby="activity-heading"
        class={`${dialogClass} inset-x-0 top-4 bottom-auto mx-auto mt-0 max-h-[calc(100dvh-2rem)] overscroll-contain`}
        onCancel={(event) => { event.preventDefault(); close(); }}>
        <div class="mb-3 flex items-center justify-between gap-3">
          <h2 id="activity-heading" class="text-xl font-semibold tracking-tight">Activity</h2>
          <DialogCloseButton ref={closeButton} onClick={close} />
        </div>
        <Show when={selected()} fallback={
          <div class="space-y-3">
            <Show when={workspace.loadingCollection()}><p role="status" class="text-sm text-muted">Loading document activity…</p></Show>
            <Show when={workspace.collectionError() || workspace.collectionRefreshError()}>
              <div class="space-y-2 rounded-lg bg-danger-soft p-3 text-sm text-danger">
                <p>Could not check library readiness.</p>
                <button type="button" class={actionClass} onClick={workspace.refreshLibrary}>Retry library readiness</button>
              </div>
            </Show>
            <Show when={!workspace.loadingCollection() && !workspace.collectionError() && !workspace.collectionRefreshError() && !uploadActive() && !entries().length}>
              <p class="text-sm text-muted">
                {workspace.page().next_cursor === null ? 'No uploads or documents need attention.' : 'No activity in the documents loaded so far.'}
              </p>
            </Show>
            <Show when={uploadActive() || entries().length}>
              <ul class="divide-y divide-line border-y border-line">
                <Show when={uploadActive()}>
                  <li><ActivityRow id="upload" name={uploadFilename(uploads.phase()) || 'Uploaded PDF'}
                    onOpen={showRecord}>
                    <Show when={uploadReadiness()} fallback={
                      <span class={`w-fit rounded-full px-2.5 py-1 text-xs font-semibold ${readinessClasses[uploadTone(uploads.phase())]}`}>
                        {uploadLabel(uploads.phase())}
                      </span>
                    }>
                      {(current) => <ReadinessBadge document={current()} stale={Boolean(uploadedDetail()?.statusError)} />}
                    </Show>
                  </ActivityRow></li>
                </Show>
                <For each={entries()} keyed={(entry) => entry.id}>
                  {(entry) => (
                    <li><ActivityRow id={entry().id} name={entry().document?.filename || entry().filename || 'Saved document'} onOpen={showRecord}>
                      <Show when={entry().document} fallback={<span class="text-xs font-semibold text-danger">Status unavailable</span>}>
                        {(current) => <ReadinessBadge document={current()} stale={entry().stale} />}
                      </Show>
                    </ActivityRow></li>
                  )}
                </For>
              </ul>
            </Show>
            <Show when={workspace.page().next_cursor !== null && !workspace.collectionError()}>
              <button type="button" class={actionClass} disabled={workspace.loadingCollection()} onClick={workspace.loadMore}>Load more documents</button>
            </Show>
          </div>
        }>
          {(id) => (
            <section aria-labelledby="activity-record-heading" class="space-y-3">
              <button type="button" ref={backButton} class={`${quietActionClass} -ml-2.5`}
                onClick={() => { setSelected(undefined); setCopyResult(''); }}>
                <span aria-hidden="true">←</span> All activity
              </button>
              <h3 id="activity-record-heading" class="text-lg font-semibold wrap-anywhere">{name()}</h3>
              <p aria-live="polite" class="text-sm font-semibold text-accent">{status()}</p>
              <dl class="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 border-y border-line py-3 text-sm">
                <dt class="text-muted">Stage</dt>
                <dd>{stage()}</dd>
                <Show when={attempts() !== undefined}>
                  <dt class="text-muted">{observedAttempts() ? 'Attempts observed here' : 'Attempts'}</dt>
                  <dd>{attempts()}</dd>
                </Show>
                <Show when={checkedAt()}>
                  {(checked) => (
                    <>
                      <dt class="text-muted">Last checked here</dt>
                      <dd><time datetime={checked().toISOString()}>{checked().toLocaleString()}</time></dd>
                    </>
                  )}
                </Show>
              </dl>
              <Show when={id() === 'upload'} fallback={
                <>
                  <Show when={document() && detail()?.statusError !== DOCUMENT_UNAVAILABLE && document()}>
                    {(current) => (
                      <p class="text-sm text-muted">
                        {processingDescription(current())}
                      </p>
                    )}
                  </Show>
                  <Show when={detail()?.statusError}>
                    <p class="text-sm text-danger">{detail()?.statusError}</p>
                  </Show>
                  <Show when={detail()?.status && detail()?.statusError !== DOCUMENT_UNAVAILABLE && detail()?.status}>
                    {(status) => <RecoveryActions document={status()} beforeUpload={close} />}
                  </Show>
                  <div class="flex flex-wrap gap-2">
                    <Show when={canCheck()}>
                      <button type="button" class={actionClass} onClick={() => workspace.checkStatus(id(), true)}>Check status</button>
                    </Show>
                    <Show when={detail()?.statusError !== DOCUMENT_UNAVAILABLE}>
                      <a class={actionClass} href={documentHref(id())} onClick={close}>View document</a>
                    </Show>
                  </div>
                </>
              }>
                <UploadStatus close={close} onDismiss={() => {
                  uploads.dismiss();
                  setSelected(undefined);
                }} />
              </Show>
              <Show when={canCopyDiagnostics()}>
                <div class="flex flex-wrap items-center gap-2 border-t border-line pt-3">
                  <button type="button" class={actionClass} onClick={() => void copyDiagnostics()}>Copy diagnostic details</button>
                  <span role="status" class="text-sm text-muted">{copyResult()}</span>
                </div>
              </Show>
            </section>
          )}
        </Show>
      </dialog>
    </>
  );
}

function ActivityRow(props: { id: string; name: string; onOpen: (id: string) => void; children: JSX.Element }) {
  return (
    <button type="button" data-activity-id={props.id} onClick={() => props.onOpen(props.id)}
      class="grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 rounded-lg px-2 py-2.5 text-left hover:bg-subtle focus-visible:-outline-offset-2">
      <strong class="text-sm font-semibold wrap-anywhere">{props.name}</strong>
      <span class="row-span-2 text-lg text-muted" aria-hidden="true">›</span>
      {props.children}
    </button>
  );
}
