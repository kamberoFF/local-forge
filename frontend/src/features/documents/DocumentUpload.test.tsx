import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { createRouter } from '@solidjs/router';
import { cleanup, fireEvent, render, waitFor, within } from '@solidjs/testing-library';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import { ChatProvider, useChat } from '../chat/chat-context';
import Activity from './Activity';
import { DocumentWorkspaceProvider } from './document-workspace';
import DocumentUpload from './DocumentUpload';
import UploadDialog from './UploadDialog';
import { UploadProvider } from './upload-context';

function AskRoute() {
  const chat = useChat();
  return <><h1>Ask PDFs</h1><output aria-label="PDF scope">{JSON.stringify(chat.composerScope())}</output></>;
}

function renderDocuments() {
  const Router = createRouter({
    routes: [
      { path: '/', component: DocumentUpload },
      { path: '/ask', component: AskRoute },
    ],
    scrollRestoration: false,
  });
  const view = render(() => (
    <UploadProvider>
      <ChatProvider>
        <Router>
          {(props) => (
            <DocumentWorkspaceProvider>
              <a href="/" noscroll="">Home</a>
              <a href="/ask" noscroll="">Ask PDFs</a>
              <Activity />
              <UploadDialog />
              {props.children}
            </DocumentWorkspaceProvider>
          )}
        </Router>
      </ChatProvider>
    </UploadProvider>
  ));
  enableDialog(view);
  return view;
}

const id = '452f9921-9ca2-4faf-b803-ae31c8b81f18';
const document = { document_id: id, filename: 'sample.pdf', attempts: 0 };
const failureToken = '5ed8cf6c-cb72-4dae-a25d-333e70b4891c';
const collectionPath = '/api/documents';
const limitsPath = `${collectionPath}/upload-limits`;
const statusPath = `${collectionPath}/${id}`;
const defaultLimits = { max_upload_bytes: 128 * 1024 * 1024, max_pages: 2000 };
const failedDocument = {
  ...document,
  status: 'failed',
  attempts: 3,
  error_code: 'password_required',
  failure_token: failureToken,
  failure_notification_confirmed: true,
};
const interruptedDocument = { ...failedDocument, error_code: 'processing_interrupted' };

function stubDocuments(
  request: (path: string, init: RequestInit) => Response | Promise<Response>,
  limits = defaultLimits,
) {
  const fetchDocument = vi.fn(async (path: string, init: RequestInit) =>
    path === limitsPath ? Response.json(limits) : request(path, init),
  );
  vi.stubGlobal('fetch', fetchDocument);
  return fetchDocument;
}

type FakeProgressEvent = { loaded: number; total: number; lengthComputable: boolean };

class FakeXhr {
  static instances: FakeXhr[] = [];

  upload = {
    onprogress: null as ((event: FakeProgressEvent) => void) | null,
    onload: null as (() => void) | null,
  };
  status = 0;
  response: unknown = undefined;
  responseType = '';
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;
  method = '';
  url = '';
  body: unknown = null;

  constructor() {
    FakeXhr.instances.push(this);
  }

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }

  send(body: unknown) {
    this.body = body;
  }

  abort() {
    this.onabort?.();
  }

  progress(loaded: number, total: number | null) {
    this.upload.onprogress?.({
      loaded,
      total: total ?? 0,
      lengthComputable: total !== null,
    });
  }

  transferComplete() {
    this.upload.onload?.();
  }

  respond(status: number, response?: unknown) {
    this.status = status;
    this.response = response;
    this.onload?.();
  }

  fail() {
    this.onerror?.();
  }

}

function stubUploads() {
  FakeXhr.instances = [];
  vi.stubGlobal('XMLHttpRequest', FakeXhr);
  return FakeXhr;
}

function stubClipboard() {
  const writeText = vi.fn(async () => {});
  vi.stubGlobal('navigator', new Proxy(navigator, {
    get: (target, key) => key === 'clipboard' ? { writeText } : Reflect.get(target, key, target),
  }));
  return writeText;
}

beforeEach(() => {
  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  window.history.replaceState(null, '', '/');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function enableDialog(view: { container: HTMLElement }) {
  for (const dialog of view.container.querySelectorAll('dialog')) {
    if (typeof dialog.showModal !== 'function') {
      Object.defineProperties(dialog, {
        showModal: { value: () => { dialog.open = true; } },
        close: { value: () => { dialog.open = false; } },
      });
    }
  }
}

test('removes an accepted upload and follows original cleanup through completion', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const completed = { ...document, status: 'completed', page_count: 1 };
  const deletionPath = `${statusPath}/deletion`;
  let statusChecks = 0;
  const fetchDocument = stubDocuments((path, init) => {
    if (init.method === 'DELETE') {
      return new Response(null, { status: 202, headers: { Location: deletionPath } });
    }
    if (path === deletionPath) {
      switch (++statusChecks) {
        case 1: return Response.json({ status: 'pending' });
        case 2: return new Response(null, { status: 503 });
        default: return new Response(null, { status: 204 });
      }
    }
    if (path === statusPath) return Response.json(completed);
    return Response.json({ items: [completed], next_cursor: null });
  });

  const view = renderDocuments();
  enableDialog(view);
  await view.findByRole('link', { name: 'sample.pdf' });
  fireEvent.click(await view.findByRole('button', { name: 'Delete document' }));
  const confirmation = await view.findByRole('dialog', { name: 'Delete document?' });
  fireEvent.click(within(confirmation).getByRole('button', { name: 'Delete permanently' }));

  expect(await view.findByText('Original PDF cleanup is pending.')).toBeInTheDocument();
  expect(view.getByText('Document deleted.')).toBeVisible();
  expect(view.queryByRole('link', { name: 'sample.pdf' })).toBeNull();
  expect(view.queryByRole('link', { name: 'Open extraction JSON' })).toBeNull();
  expect(fetchDocument).toHaveBeenCalledWith(statusPath, expect.objectContaining({ method: 'DELETE' }));
  fireEvent.click(await view.findByRole('button', { name: 'Retry cleanup status' }, { timeout: 3000 }));
  expect(await view.findByText('Document deleted and original PDF removed.'))
    .toBeInTheDocument();
});

async function openUpload(view: ReturnType<typeof renderDocuments>) {
  fireEvent.click(view.getByRole('button', { name: 'Upload PDF' }));
  return view.findByRole('form', { name: 'Upload a PDF' });
}

async function beginUpload(view: ReturnType<typeof renderDocuments>, file: File) {
  const form = await openUpload(view);
  await waitFor(() => expect(within(form).getByRole('button', { name: 'Upload PDF' })).toBeEnabled());
  fireEvent.change(view.getByLabelText('PDF file'), { target: { files: [file] } });
  fireEvent.submit(form);
}

async function openActivity(view: ReturnType<typeof renderDocuments>, item: string) {
  fireEvent.click(view.getByRole('button', { name: 'Activity' }));
  const activity = await view.findByRole('dialog', { name: 'Activity' });
  fireEvent.click(await within(activity).findByRole('button', { name: new RegExp(item) }));
  return activity;
}

async function retryUpload(activity: HTMLElement, file: File) {
  fireEvent.change(within(activity).getByLabelText('Choose the same PDF to retry'), { target: { files: [file] } });
  fireEvent.click(await within(activity).findByRole('button', { name: 'Retry upload' }));
}

function sentUploadId(xhr: FakeXhr | undefined) {
  const body = xhr?.body;
  expect(body).toBeInstanceOf(FormData);
  const uploadId = body instanceof FormData ? body.get('upload_id') : null;
  expect(uploadId).toMatch(/^[a-f\d-]{36}$/);
  return uploadId;
}

test('keeps upload progress and confirmation in the shell when navigating to Ask', async () => {
  const requests = stubUploads().instances;
  stubDocuments((path) => path === statusPath
    ? Response.json({ ...document, status: 'failed', error_code: 'password_required', failure_token: failureToken, failure_notification_confirmed: true })
    : Response.json({ items: [], next_cursor: null }));
  const view = renderDocuments();
  await beginUpload(view, new File(['%PDF-sample'], 'sample.pdf'));
  let shell = await view.findByRole('region', { name: 'Upload status' });
  expect(within(shell).getByRole('progressbar')).not.toHaveAttribute('value');
  requests[0]?.progress(5, null);
  expect(await within(shell).findByText(/5 bytes sent/)).toBeVisible();
  fireEvent.click(within(view.getByRole('dialog', { name: 'Activity' })).getByRole('button', { name: 'Close' }));
  fireEvent.click(view.getByRole('link', { name: 'Ask PDFs' }));
  expect(await view.findByRole('heading', { name: 'Ask PDFs' })).toBeVisible();
  const activity = await openActivity(view, 'sample.pdf');
  shell = await within(activity).findByRole('region', { name: 'Upload status' });
  requests[0]?.progress(15, 30);
  await waitFor(() => expect(within(shell).getByRole('progressbar')).toHaveAttribute('value', '15'));
  expect(within(shell).getByText(/15 bytes of 30 bytes/)).toBeVisible();
  expect(window.dispatchEvent(new Event('beforeunload', { cancelable: true }))).toBe(false);
  requests[0]?.transferComplete();
  expect(await within(activity).findByText('Waiting for confirmation')).toBeVisible();
  expect(window.dispatchEvent(new Event('beforeunload', { cancelable: true }))).toBe(false);
  requests[0]?.respond(202, { ...document, status: 'processing' });
  expect(await within(shell).findByRole('link', { name: 'View document' })).toHaveAttribute('href', `/?document=${id}`);
  expect(window.dispatchEvent(new Event('beforeunload', { cancelable: true }))).toBe(true);
  expect(sessionStorage.length).toBe(0);
});

test('keeps an unconfirmed upload ID after reload, a failed read, and an absent read', async () => {
  const requests = stubUploads().instances;
  let uploadChecks = 0;
  const fetchDocument = stubDocuments((path) => {
    if (path.startsWith(`${collectionPath}/uploads/`)) {
      return ++uploadChecks === 1 ? new Response(null, { status: 503 }) : Response.json({ status: 'absent' });
    }
    return Response.json({ items: [], next_cursor: null });
  });
  const file = new File(['%PDF-sample'], 'sample.pdf');
  const firstView = renderDocuments();
  await beginUpload(firstView, file);
  const uploadId = sentUploadId(requests[0]);
  requests[0]?.fail();
  expect(await firstView.findByText('Upload unconfirmed')).toBeVisible();
  firstView.unmount();

  const view = renderDocuments();
  const activity = await openActivity(view, 'sample.pdf');
  expect(await within(activity).findByText('Upload unconfirmed')).toBeVisible();
  fireEvent.click(view.getByRole('button', { name: 'Check status' }));
  expect(await view.findByText(/Could not check upload status/)).toBeVisible();
  fireEvent.click(view.getByRole('button', { name: 'Check status' }));
  expect(await view.findByText(/server has no record/)).toBeVisible();
  expect(fetchDocument.mock.calls.filter(([path]) => path === `${collectionPath}/uploads/${uploadId}`)).toHaveLength(2);

  await retryUpload(activity, file);
  expect(sentUploadId(requests[1])).toBe(uploadId);
  requests[1]?.respond(409);
  expect(await view.findByText('Retry rejected')).toBeVisible();
  expect(view.getByRole('button', { name: 'Check status' })).toBeVisible();
  expect(sessionStorage.length).toBe(1);
  await retryUpload(activity, file);
  expect(sentUploadId(requests[2])).toBe(uploadId);
  requests[2]?.respond(413);
  expect(await view.findByRole('alert')).toHaveTextContent('exceeds the server’s upload size limit');
  expect(view.queryByText('Upload unconfirmed')).toBeNull();
  expect(sessionStorage.length).toBe(0);
});

test('finds the accepted document after the upload response is lost and the page reloads', async () => {
  const requests = stubUploads().instances;
  stubDocuments(() => Response.json({ items: [], next_cursor: null }));
  const firstView = renderDocuments();
  await beginUpload(firstView, new File(['%PDF-sample'], 'sample.pdf'));
  const uploadId = sentUploadId(requests[0]);
  requests[0]?.transferComplete();
  requests[0]?.respond(202, { document_id: 'invalid' });
  expect(await firstView.findByText('Upload unconfirmed')).toBeVisible();
  firstView.unmount();

  const fetchDocument = stubDocuments((path) => {
    if (path === `${collectionPath}/uploads/${uploadId}`) {
      return Response.json({ status: 'accepted', document_id: id });
    }
    if (path === statusPath) return Response.json(failedDocument);
    return Response.json({ items: [], next_cursor: null });
  });
  const view = renderDocuments();
  const activity = await openActivity(view, 'sample.pdf');
  fireEvent.click(await view.findByRole('button', { name: 'Check status' }));
  expect(await within(activity).findByRole('link', { name: 'View document' }))
    .toHaveAttribute('href', `/?document=${id}`);
  expect(fetchDocument).toHaveBeenCalledWith(statusPath, expect.anything());
  expect(requests).toHaveLength(1);
  expect(sessionStorage.length).toBe(0);
});

test('describes the loaded page when Activity has older documents to check', async () => {
  const ready = { ...document, status: 'completed', page_count: 1, index: { status: 'ready', attempts: 1 } };
  const older = { ...failedDocument, document_id: '13d45ca0-3608-4e8d-a481-e03cd2c60e91', filename: 'Older PDF.pdf' };
  stubDocuments((path) => Response.json(path.includes('cursor=older')
    ? { items: [older], next_cursor: null }
    : { items: [ready], next_cursor: 'older' }));
  const view = renderDocuments();
  fireEvent.click(await view.findByRole('button', { name: 'Activity' }));
  const activity = within(await view.findByRole('dialog', { name: 'Activity' }));
  expect(await activity.findByText('No activity in the documents loaded so far.')).toBeVisible();
  expect(activity.queryByText('No uploads or documents need attention.')).toBeNull();
  fireEvent.click(activity.getByRole('button', { name: 'Load more documents' }));
  expect(await activity.findByRole('button', { name: /Older PDF\.pdf/ })).toBeVisible();
});

test('checks and retries a failed index from Activity without claiming readiness early', async () => {
  window.history.replaceState(null, '', '/ask');
  const failedIndex = {
    ...document, status: 'completed', page_count: 2,
    index: { status: 'failed', attempts: 3, failure_token: failureToken },
  };
  const pending = { ...failedIndex, index: { status: 'pending', attempts: 0 } };
  const ready = { ...failedIndex, index: { status: 'ready', attempts: 1 } };
  let current: typeof failedIndex | typeof pending = failedIndex;
  let available = false;
  const retryResponse = Promise.withResolvers<Response>();
  const fetchDocument = stubDocuments((path) => {
    if (path.endsWith('/retry-index')) return retryResponse.promise;
    if (path === statusPath) {
      return available ? Response.json(current) : new Response(null, { status: 503 });
    }
    return Response.json({ items: [current], next_cursor: null });
  });
  const clipboard = stubClipboard();

  const view = renderDocuments();
  const activity = await openActivity(view, 'sample.pdf');
  const record = within(activity);
  expect(await record.findByText('Could not check document readiness.')).toBeVisible();
  expect(record.queryByRole('button', { name: 'Retry indexing' })).toBeNull();
  available = true;
  fireEvent.click(record.getByRole('button', { name: 'Check status' }));
  const retry = await record.findByRole('button', { name: 'Retry indexing' });
  expect(record.getByText('Search preparation')).toBeVisible();
  expect(record.getByText('Last checked here')).toBeVisible();
  fireEvent.click(record.getByRole('button', { name: 'Copy diagnostic details' }));
  expect(await record.findByText('Diagnostic details copied.')).toBeVisible();
  expect(clipboard).toHaveBeenCalledWith(expect.stringContaining('Attempts: 3'));
  expect(clipboard).toHaveBeenCalledWith(expect.not.stringContaining(failureToken));

  fireEvent.click(retry);
  fireEvent.click(retry);
  expect(record.getByText('Indexing failed')).toBeVisible();
  expect(record.queryByText('Ready to ask')).toBeNull();
  expect(fetchDocument.mock.calls.filter(([path]) => path.endsWith('/retry-index'))).toHaveLength(1);
  current = pending;
  retryResponse.resolve(Response.json(pending, { status: 202 }));
  expect(await record.findByText('Queued for indexing')).toBeVisible();
  expect(record.queryByText('Ready to ask')).toBeNull();
  current = ready;
  expect(await record.findByText('Ready to ask', {}, { timeout: 3000 })).toBeVisible();
  expect(record.getByRole('link', { name: 'View document' })).toHaveAttribute('href', `/?document=${id}`);
  fireEvent.click(record.getByRole('button', { name: 'All activity' }));
  expect(await record.findByRole('button', { name: /sample\.pdf.*Ready to ask/ })).toBeVisible();
});

test('opens an unlocked replacement from Activity and copies the public extraction error', async () => {
  window.history.replaceState(null, '', '/ask');
  stubDocuments((path) => Response.json(path === statusPath
    ? failedDocument : { items: [failedDocument], next_cursor: null }));
  const clipboard = stubClipboard();
  const view = renderDocuments();
  const activity = within(await openActivity(view, 'sample.pdf'));
  const replacement = await activity.findByRole('button', { name: 'Upload unlocked PDF' });
  expect(activity.getByText('The PDF requires a password.')).toBeVisible();
  expect(activity.queryByRole('button', { name: 'Replay extraction' })).toBeNull();
  fireEvent.click(activity.getByRole('button', { name: 'Copy diagnostic details' }));
  expect(await activity.findByText('Diagnostic details copied.')).toBeVisible();
  expect(clipboard).toHaveBeenCalledWith(expect.stringContaining('Extraction error: password_required'));
  expect(clipboard).toHaveBeenCalledWith(expect.not.stringContaining(failureToken));
  fireEvent.click(replacement);
  const upload = await view.findByRole('dialog', { name: 'Upload unlocked PDF' });
  expect(within(upload).getByLabelText('PDF file')).toBeVisible();
  expect(view.queryByRole('dialog', { name: 'Activity' })).toBeNull();
});

test('confirms the filename as text and keeps the upload available after a failed delete', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const filename = '<img src=x onerror=alert(1)>.pdf';
  const completed = { ...document, filename, status: 'completed', page_count: 1 };
  let deleteCount = 0;
  stubDocuments((path, init) => {
    if (init.method === 'DELETE') {
      expect(path).toBe(statusPath);
      return new Response(null, { status: ++deleteCount === 1 ? 503 : 204 });
    }
    return Response.json(path === statusPath
      ? completed
      : { items: [completed], next_cursor: null });
  });

  const view = renderDocuments();
  enableDialog(view);
  const trigger = await view.findByRole('button', { name: 'Delete document' });
  fireEvent.click(trigger);
  const confirmation = await view.findByRole('dialog', { name: 'Delete document?' });
  expect(within(confirmation).getByText(filename)).toBeInTheDocument();
  expect(confirmation.querySelector('img')).toBeNull();
  fireEvent.click(within(confirmation).getByRole('button', { name: 'Cancel' }));
  await waitFor(() => expect(view.queryByRole('dialog')).toBeNull());
  expect(trigger).toHaveFocus();
  expect(deleteCount).toBe(0);

  fireEvent.click(trigger);
  fireEvent.click(await view.findByRole('button', { name: 'Delete permanently' }));
  expect(await view.findByRole('alert')).toHaveTextContent('Could not delete the document.');
  expect(view.getByRole('link', { name: filename })).toBeInTheDocument();
  fireEvent.click(view.getByRole('button', { name: 'Retry deletion' }));
  fireEvent.click(await view.findByRole('button', { name: 'Delete permanently' }));
  expect(await view.findByText('Document deleted and original PDF removed.')).toBeInTheDocument();
  expect(deleteCount).toBe(2);
});

test('resumes accepted cleanup on revisits and keeps late responses out of other selections', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const completed = { ...document, status: 'completed', page_count: 1 };
  const otherId = '0f9c4494-6974-4702-8890-eec63296a5dd';
  const other = { ...completed, document_id: otherId, filename: 'other.pdf', page_count: 2 };
  const deletion = Promise.withResolvers<Response>();
  const delayedPage = Promise.withResolvers<Response>();
  const deletionPath = `${statusPath}/deletion`;
  let cleanupComplete = false;
  const fetchDocument = stubDocuments((path, init) => {
    if (init.method === 'DELETE') return deletion.promise;
    if (path === deletionPath) {
      return cleanupComplete
        ? new Response(null, { status: 204 })
        : Response.json({ status: 'pending' });
    }
    if (path === statusPath) return Response.json(completed);
    if (path.endsWith(otherId)) return Response.json(other);
    if (path.includes('?cursor=')) return delayedPage.promise;
    return Response.json({ items: [completed, other], next_cursor: 'second' });
  });

  const view = renderDocuments();
  enableDialog(view);
  fireEvent.click(await view.findByRole('button', { name: 'Load more documents' }));
  fireEvent.click(await view.findByRole('button', { name: 'Delete document' }));
  const submit = await view.findByRole('button', { name: 'Delete permanently' });
  fireEvent.click(submit);
  fireEvent.click(submit);
  fireEvent.click(view.getByRole('link', { name: 'other.pdf' }));
  expect(await view.findByText('2 pages extracted')).toBeInTheDocument();

  deletion.resolve(new Response(null, {
    status: 202, headers: { Location: deletionPath },
  }));
  await waitFor(() => expect(view.queryByRole('link', { name: 'sample.pdf' })).toBeNull());
  delayedPage.resolve(Response.json({ items: [completed], next_cursor: null }));
  await waitFor(() => expect(view.queryByRole('button', { name: 'Load more documents' })).toBeNull());

  expect(view.queryByRole('link', { name: 'sample.pdf' })).toBeNull();
  expect(view.queryByText('Original PDF cleanup is pending.')).toBeNull();
  expect(view.getByText('2 pages extracted')).toBeInTheDocument();
  expect(window.location.search).toBe(`?document=${otherId}`);
  expect(fetchDocument.mock.calls.filter(([, request]) => request.method === 'DELETE'))
    .toEqual([[statusPath, expect.anything()]]);

  window.history.back();
  expect(await view.findByText('Document deleted.')).toBeInTheDocument();
  expect(await view.findByText('Original PDF cleanup is pending.')).toBeInTheDocument();
  await waitFor(() => expect(fetchDocument.mock.calls.filter(([path]) => path === deletionPath))
    .toHaveLength(1));

  fireEvent.click(view.getByRole('link', { name: 'other.pdf' }));
  expect(await view.findByText('2 pages extracted')).toBeInTheDocument();
  cleanupComplete = true;
  window.history.back();
  expect(await view.findByText('Document deleted and original PDF removed.')).toBeInTheDocument();

  fireEvent.click(view.getByRole('link', { name: 'other.pdf' }));
  expect(await view.findByText('2 pages extracted')).toBeInTheDocument();
  window.history.back();
  expect(await view.findByText('Document deleted and original PDF removed.')).toBeInTheDocument();
  expect(fetchDocument.mock.calls.filter(([path]) => path === deletionPath)).toHaveLength(2);
});

test('reports accepted cleanup after returning while the delete request is in flight', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const completed = { ...document, status: 'completed', page_count: 1 };
  const deletion = Promise.withResolvers<Response>();
  const deletionPath = `${statusPath}/deletion`;
  const fetchDocument = stubDocuments((path, init) => {
    if (init.method === 'DELETE') return deletion.promise;
    if (path === deletionPath) return Response.json({ status: 'pending' });
    return Response.json(path === statusPath
      ? completed
      : { items: [completed], next_cursor: null });
  });

  const view = renderDocuments();
  enableDialog(view);
  fireEvent.click(await view.findByRole('button', { name: 'Delete document' }));
  fireEvent.click(await view.findByRole('button', { name: 'Delete permanently' }));
  fireEvent.click(view.getByRole('link', { name: 'Home' }));
  await waitFor(() => expect(view.queryByRole('button', { name: 'Deleting document…' })).toBeNull());
  window.history.back();
  expect(await view.findByRole('button', { name: 'Deleting document…' })).toBeDisabled();

  deletion.resolve(new Response(null, {
    status: 202, headers: { Location: deletionPath },
  }));
  expect(await view.findByText('Original PDF cleanup is pending.')).toBeInTheDocument();
  expect(view.getByText('Document deleted.')).toBeInTheDocument();
  expect(fetchDocument.mock.calls.filter(([path]) => path === deletionPath)).toHaveLength(1);
});

test('shows configured PDF limits and rejects an oversized file before uploading', async () => {
  const fetchDocument = stubDocuments(
    () => Response.json({ items: [], next_cursor: null }),
    { max_upload_bytes: 8, max_pages: 500 },
  );
  const view = renderDocuments();
  const form = await openUpload(view);
  expect(await view.findByText('Maximum 8 bytes and 500 pages per PDF.')).toBeVisible();

  const input = view.getByLabelText('PDF file');
  const file = new File(['123456789'], 'large.pdf', { type: 'application/pdf' });
  fireEvent.change(input, { target: { files: [file] } });
  fireEvent.submit(form);

  expect(await view.findByRole('alert')).toHaveTextContent('Choose a PDF of 8 bytes or less.');
  expect(fetchDocument.mock.calls.some(([, init]) => init.method === 'POST')).toBe(false);
});

test('waits for configured upload limits and offers a retry when the read fails', async () => {
  const requests = stubUploads().instances;
  let limitsReads = 0;
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path !== limitsPath) return Response.json({ items: [], next_cursor: null });
    return ++limitsReads === 1
      ? new Response(null, { status: 503 })
      : Response.json(defaultLimits);
  }));
  const view = renderDocuments();
  const form = await openUpload(view);
  const submit = within(form).getByRole('button', { name: 'Upload PDF' });
  expect(submit).toBeDisabled();
  fireEvent.change(view.getByLabelText('PDF file'), {
    target: { files: [new File(['%PDF-sample'], 'sample.pdf')] },
  });
  fireEvent.submit(form);
  expect(requests).toHaveLength(0);
  fireEvent.click(await view.findByRole('button', { name: 'Retry limits' }));
  await waitFor(() => expect(submit).toBeEnabled());
  expect(within(form).getByText('Maximum 128 MiB and 2,000 pages per PDF.')).toBeVisible();
});

test('uploads a PDF, follows its persisted status, and preserves the link', async () => {
  const requests = stubUploads().instances;
  let uploaded = false;
  const completed = { ...document, status: 'completed', attempts: 1, page_count: 2 };
  const statuses = [
    { ...document, status: 'processing', attempts: 1 },
    { ...completed, index: { status: 'pending', attempts: 0 } },
    { ...completed, index: { status: 'pending', attempts: 1 } },
    { ...completed, index: { status: 'processing', attempts: 2 } },
    { ...completed, index: { status: 'ready', attempts: 2 } },
  ];
  let current = statuses[0];
  stubDocuments((path) => {
    if (path === statusPath) {
      return Response.json(current);
    }
    return Response.json({
      items: uploaded ? [current] : [],
      next_cursor: null,
    });
  });

  const { artifact } = await captureArtifact(
    async () => {
      const view = renderDocuments();
      await beginUpload(view, new File(['pdf fixture'], 'sample.pdf', { type: 'application/pdf' }));
      uploaded = true;
      requests[0]?.respond(202, { ...document, status: 'pending' });
      const shell = await view.findByRole('region', { name: 'Upload status' });
      fireEvent.click(await within(shell).findByRole('link', { name: 'View document' }));

      const status = await view.findByRole('region', { name: 'Processing status' });
      expect(await within(status).findByText('Extracting text')).toBeInTheDocument();
      expect(new URL(window.location.href).searchParams.get('document')).toBe(
        id,
      );
      const collection = view.getByRole('region', { name: 'Saved documents' });
      expect(await within(collection).findByRole('link', { name: 'sample.pdf' }))
        .toBeInTheDocument();
      const labels = ['Queued for indexing', 'Queued for indexing · Waiting to retry', 'Preparing for search', 'Ready to ask'];
      for (const [step, label] of labels.entries()) {
        current = statuses[step + 1];
        expect(await within(status).findByText(label, {}, { timeout: 3000 })).toBeInTheDocument();
        expect(await within(collection).findByText(label)).toBeInTheDocument();
      }
      expect(within(status).getByText('2 pages extracted')).toBeInTheDocument();
      const ask = within(status).getByRole('button', { name: 'Ask about this PDF' });
      await waitFor(() => expect(ask).toBeEnabled());
      fireEvent.click(ask);
      expect(await view.findByRole('heading', { name: 'Ask PDFs' })).toBeVisible();
      expect(window.location.pathname).toBe('/ask');
      expect(JSON.parse(view.getByRole('status', { name: 'PDF scope' }).textContent ?? '')).toEqual({
        kind: 'selected', documents: [{ document_id: id, filename: 'sample.pdf' }],
      });
    },
    { scenario: 'document-upload' },
  );

  expectNoDiagnostics(artifact);
}, 12_000);

test('refreshes a saved row through indexing without making individual status requests', async () => {
  const completed = { ...document, status: 'completed', page_count: 1 };
  const ready = { ...completed, index: { status: 'ready', attempts: 1 } };
  let calls = 0;
  const fetchDocument = stubDocuments((path) => {
    if (path !== collectionPath) return Response.json({}, { status: 404 });
    const summary = ++calls === 1
      ? { ...completed, index: { status: 'processing', attempts: 1 } }
      : ready;
    return Response.json({ items: [summary], next_cursor: null });
  });
  const view = renderDocuments();
  const collection = await view.findByRole('region', { name: 'Saved documents' });
  expect(await within(collection).findByText('Preparing for search')).toBeInTheDocument();
  expect(await within(collection).findByText('Ready to ask', {}, { timeout: 3000 })).toBeInTheDocument();
  expect(fetchDocument.mock.calls.some(([path]) => path === statusPath)).toBe(false);
});

test.each(['library', 'document'])('labels stale %s readiness and lets the user retry it', async (source) => {
  if (source === 'document') window.history.replaceState(null, '', `/?document=${id}`);
  const completed = { ...document, status: 'completed', page_count: 1 };
  const preparing = { ...completed, index: { status: 'processing', attempts: 1 } };
  const ready = { ...completed, index: { status: 'ready', attempts: 1 } };
  const monitoredPath = source === 'library' ? collectionPath : statusPath;
  let monitoredReads = 0;
  let available = false;
  stubDocuments((path) => {
    if (path === monitoredPath && ++monitoredReads > 1 && !available) {
      return Response.json({}, { status: 503 });
    }
    const summary = available ? ready : preparing;
    return Response.json(path === statusPath ? summary : { items: [summary], next_cursor: null });
  });
  const view = renderDocuments();
  const library = await view.findByRole('region', { name: 'Saved documents' });
  expect(await within(library).findByText('Preparing for search')).toBeInTheDocument();
  const retry = await view.findByRole('button', { name: `Retry ${source} readiness` }, { timeout: 3000 });
  expect(within(library).getByText('Preparing for search · Stale')).toBeInTheDocument();
  if (source === 'document') expect(view.getByText('Last known readiness is stale.')).toBeInTheDocument();
  available = true;
  fireEvent.click(retry);
  expect(await within(library).findByText('Ready to ask')).toBeInTheDocument();
});

test('marks a saved row stale when its first detail read fails', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const ready = {
    ...document, status: 'completed', page_count: 1, index: { status: 'ready', attempts: 1 },
  };
  stubDocuments((path) => path === statusPath
    ? Response.json({}, { status: 503 })
    : Response.json({ items: [ready], next_cursor: null }));
  const view = renderDocuments();
  const library = view.getByRole('region', { name: 'Saved documents' });
  expect(await within(library).findByText('Ready to ask · Stale')).toBeInTheDocument();
  expect(view.getByRole('button', { name: 'Retry document readiness' })).toBeInTheDocument();
});

test('distinguishes a failed index, a textless PDF, and an unavailable index', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const completed = { ...document, status: 'completed', page_count: 1 };
  const indexed = (status: string) => ({ ...completed, index: { status, attempts: 3 } });
  let current: object = { ...completed, index: { status: 'failed', attempts: 3, failure_token: failureToken } };
  let retryCount = 0;
  const fetchDocument = stubDocuments((path, init) => {
    if (path === statusPath) return Response.json(current);
    if (path === `${statusPath}/retry-index` && init.method === 'POST') {
      retryCount++;
      current = indexed('no_text');
      return Response.json({}, { status: 409 });
    }
    return Response.json({
      items: [current, { ...completed, document_id: 'c4e6f252-9e9e-4c9c-8d94-7f21abe233e8', filename: 'old.pdf' }],
      next_cursor: null,
    });
  });

  const view = renderDocuments();
  const details = await view.findByRole('region', { name: 'Processing status' });
  const library = view.getByRole('region', { name: 'Saved documents' });
  expect(within(details).getByText('Indexing failed')).toBeInTheDocument();
  expect(within(library).getByText('Index unavailable')).toBeInTheDocument();
  const retry = within(details).getByRole('button', { name: 'Retry indexing' });
  fireEvent.click(retry);
  fireEvent.click(retry);
  expect(await view.findByText('Upload a PDF with extractable text to ask questions about it.')).toBeInTheDocument();
  expect(within(library).getByText('No searchable text')).toBeInTheDocument();
  expect(view.getByRole('link', { name: 'Open extraction JSON' })).toBeInTheDocument();
  expect(view.getByRole('link', { name: 'Open PDF preview' })).toHaveAttribute('href', `/documents/${id}`);
  expect(fetchDocument).toHaveBeenCalledWith(`${statusPath}/retry-index`, expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ failure_token: failureToken }),
  }));
  expect(retryCount).toBe(1);
});

test('opens a saved status URL and displays an extraction failure', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  stubDocuments((path) =>
    Response.json(
      path === statusPath ? failedDocument : { items: [], next_cursor: null },
    ),
  );

  const view = renderDocuments();
  expect(
    await view.findByText('The PDF requires a password.'),
  ).toBeInTheDocument();
  expect(view.getByText('3 attempts')).toBeInTheDocument();
});

test('loads the collection, recovers from an error, and shows an empty result', async () => {
  let finish: (response: Response) => void = () => {};
  const initialRequest = new Promise<Response>((resolve) => { finish = resolve; });
  let requests = 0;
  stubDocuments(() =>
    requests++ === 0
      ? initialRequest
      : Response.json({ items: [], next_cursor: null }),
  );

  const view = renderDocuments();
  expect(await view.findByText('Loading documents…')).toBeInTheDocument();
  finish(Response.json({}, { status: 503 }));
  fireEvent.click(await view.findByRole('button', { name: 'Retry loading documents' }));
  expect(await view.findByText('No documents yet.')).toBeInTheDocument();
});

test('loads a second page and opens a selected extraction with an inert filename', async () => {
  const filename = '<img src=x onerror=alert(1)>.pdf';
  const completed = { ...document, filename, status: 'completed', page_count: 1 };
  stubDocuments((path) => {
    if (path === statusPath) return Response.json(completed);
    return Response.json(path === collectionPath
      ? { items: [{ ...failedDocument, document_id: failureToken }], next_cursor: 'next' }
      : { items: [completed], next_cursor: null });
  });

  const view = renderDocuments();
  fireEvent.click(await view.findByRole('button', { name: 'Load more documents' }));
  fireEvent.click(await view.findByRole('link', { name: filename }), { button: 0 });
  expect(await view.findByRole('link', { name: 'Open extraction JSON' }))
    .toHaveAttribute('href', `${statusPath}/extraction`);
  expect(view.container.querySelector('img')).toBeNull();
  expect(window.location.search).toBe(`?document=${id}`);
  fireEvent.click(view.getByRole('link', { name: 'Home' }), { button: 0 });
  await waitFor(() => {
    expect(window.location.search).toBe('');
    expect(view.queryByRole('region', { name: 'Processing status' })).toBeNull();
  });
});

test('checks notification status, prevents duplicate replay, and follows the same document', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  let finish: (response: Response) => void = () => {};
  const inFlight = new Promise<Response>((resolve) => { finish = resolve; });
  let statusChecks = 0;
  const completed = { ...document, status: 'completed', attempts: 1, page_count: 1 };
  const fetchDocument = stubDocuments((path) => {
    if (path.endsWith('/replay')) return inFlight;
    if (path === statusPath) {
      const check = ++statusChecks;
      return Response.json(check <= 2
        ? { ...interruptedDocument, failure_notification_confirmed: check === 2 }
        : completed);
    }
    return Response.json({ items: [interruptedDocument], next_cursor: null });
  });

  const view = renderDocuments();
  expect(await view.findByText('Waiting for the failure notification to be confirmed.'))
    .toBeInTheDocument();
  fireEvent.click(view.getByRole('button', { name: 'Check status again' }));
  const replay = await view.findByRole('button', { name: 'Replay extraction' });
  await waitFor(() => expect(replay).toBeEnabled());
  fireEvent.click(replay);
  fireEvent.click(replay);
  expect(fetchDocument.mock.calls.filter(([path]) => path.endsWith('/replay')))
    .toHaveLength(1);
  expect(fetchDocument).toHaveBeenCalledWith(`${statusPath}/replay`, expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ failure_token: failureToken }),
  }));
  finish(Response.json({ ...document, status: 'pending' }, { status: 202 }));

  expect(await view.findByRole('link', { name: 'Open extraction JSON' })).toBeInTheDocument();
  const collection = view.getByRole('region', { name: 'Saved documents' });
  expect(within(collection).getByText('Index unavailable')).toBeInTheDocument();
  expect(window.location.search).toBe(`?document=${id}`);
});

test('keeps a failed selection after a service error and refetches after a conflict', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  let replayRequests = 0;
  stubDocuments((path) => {
    if (path.endsWith('/replay')) {
      return Response.json({}, { status: ++replayRequests === 1 ? 503 : 409 });
    }
    if (path === statusPath) {
      return Response.json(replayRequests === 2
        ? { ...document, status: 'processing', attempts: 1 }
        : { ...failedDocument, error_code: '<unfamiliar>' });
    }
    return Response.json({ items: [], next_cursor: null });
  });

  const view = renderDocuments();
  expect(await view.findByText('Processing failed.')).toBeInTheDocument();
  fireEvent.click(view.getByRole('button', { name: 'Replay extraction' }));
  expect(await view.findByRole('alert')).toHaveTextContent('Could not replay extraction.');
  expect(window.location.search).toBe(`?document=${id}`);
  fireEvent.click(view.getByRole('button', { name: 'Replay extraction' }));
  expect(await view.findByText('Extracting text and page references.')).toBeInTheDocument();
  expect(view.queryByRole('alert')).toBeNull();
});

test('updates the replayed row after another document is selected', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const otherId = '0f9c4494-6974-4702-8890-eec63296a5dd';
  const other = { ...document, document_id: otherId, filename: 'other.pdf' };
  let replayed = false;
  let finished = false;
  stubDocuments((path) => {
    if (path.endsWith('/replay')) {
      replayed = true;
      return Response.json({ ...document, status: 'pending' }, { status: 202 });
    }
    if (path === statusPath) {
      if (!replayed) return Response.json(interruptedDocument);
      if (!finished) return Response.json({ ...document, status: 'pending' });
      return Response.json({ ...document, status: 'completed', page_count: 1 });
    }
    const otherCompleted = { ...other, status: 'completed', page_count: 2 };
    if (path.endsWith(otherId)) return Response.json(otherCompleted);
    return Response.json({ items: [interruptedDocument, otherCompleted], next_cursor: null });
  });

  const view = renderDocuments();
  fireEvent.click(await view.findByRole('button', { name: 'Replay extraction' }));
  expect(await view.findByText('Waiting for a worker.')).toBeInTheDocument();
  fireEvent.click(await view.findByRole('link', { name: 'other.pdf' }));
  expect(await view.findByText('2 pages extracted')).toBeInTheDocument();
  const status = view.getByRole('region', { name: 'Processing status' });
  finished = true;

  const collection = view.getByRole('region', { name: 'Saved documents' });
  expect(await within(collection).findByText('Index unavailable', {}, { timeout: 3000 }))
    .toBeInTheDocument();
  expect(within(status).getByText('other.pdf')).toBeInTheDocument();
  expect(window.location.search).toBe(`?document=${otherId}`);
});

test('keeps a completed replay status when an older collection response arrives late', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  const otherId = '0f9c4494-6974-4702-8890-eec63296a5dd';
  const other = {
    ...document, document_id: otherId, filename: 'other.pdf', status: 'pending',
  };
  let finishPage: (response: Response) => void = () => {};
  const delayedPage = new Promise<Response>((resolve) => { finishPage = resolve; });
  let statusChecks = 0;
  stubDocuments((path) => {
    if (path === statusPath) {
      statusChecks++;
      if (statusChecks === 1) return Response.json(interruptedDocument);
      if (statusChecks === 2) return Response.json({ ...document, status: 'pending' });
      return Response.json({ ...document, status: 'completed', page_count: 1 });
    }
    if (path.endsWith('/replay')) {
      return Response.json({ ...document, status: 'pending' }, { status: 202 });
    }
    if (path.endsWith(otherId)) return Response.json(other);
    if (path.includes('?cursor=')) return delayedPage;
    return Response.json({ items: [other], next_cursor: 'second' });
  });

  const view = renderDocuments();
  fireEvent.click(await view.findByRole('button', { name: 'Load more documents' }));
  fireEvent.click(await view.findByRole('button', { name: 'Replay extraction' }));
  expect(await view.findByText('Waiting for a worker.')).toBeInTheDocument();
  fireEvent.click(view.getByRole('link', { name: 'other.pdf' }));
  await waitFor(() => expect(window.location.search).toBe(`?document=${otherId}`));
  await waitFor(() => expect(statusChecks).toBe(3), { timeout: 3000 });
  finishPage(Response.json({ items: [interruptedDocument], next_cursor: null }));

  const collection = view.getByRole('region', { name: 'Saved documents' });
  expect(await within(collection).findByText('Index unavailable')).toBeInTheDocument();
});
