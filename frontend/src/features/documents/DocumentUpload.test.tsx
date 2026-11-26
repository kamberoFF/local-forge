import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { createRouter } from '@solidjs/router';
import { cleanup, fireEvent, render, waitFor, within } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';

import DocumentUpload from './DocumentUpload';

function renderDocuments() {
  const Router = createRouter({
    routes: [{ path: '/', component: DocumentUpload }],
    scrollRestoration: false,
  });
  return render(() => (
    <Router>
      {(props) => (
        <>
          <a href="/" noscroll="">Home</a>
          {props.children}
        </>
      )}
    </Router>
  ));
}

const id = '452f9921-9ca2-4faf-b803-ae31c8b81f18';
const document = { document_id: id, filename: 'sample.pdf', attempts: 0 };
const failureToken = '5ed8cf6c-cb72-4dae-a25d-333e70b4891c';
const collectionPath = '/api/documents';
const statusPath = `${collectionPath}/${id}`;
const failedDocument = {
  ...document,
  status: 'failed',
  attempts: 3,
  error_code: 'password_required',
  failure_token: failureToken,
  failure_notification_confirmed: true,
};

function stubDocuments(
  request: (path: string, init: RequestInit) => Response | Promise<Response>,
) {
  const fetchDocument = vi.fn(async (path: string, init: RequestInit) =>
    request(path, init),
  );
  vi.stubGlobal('fetch', fetchDocument);
  return fetchDocument;
}

afterEach(() => {
  cleanup();
  window.history.replaceState(null, '', '/');
  vi.unstubAllGlobals();
});

function enableDialog(view: ReturnType<typeof renderDocuments>) {
  const dialog = view.container.querySelector('dialog');
  if (dialog && typeof dialog.showModal !== 'function') {
    Object.defineProperties(dialog, {
      showModal: { value: () => { dialog.open = true; } },
      close: { value: () => { dialog.open = false; } },
    });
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
      return ++statusChecks === 1
        ? Response.json({ status: 'pending' })
        : new Response(null, { status: 204 });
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
  expect(view.queryByRole('link', { name: 'sample.pdf' })).toBeNull();
  expect(view.queryByRole('link', { name: 'Open extraction JSON' })).toBeNull();
  expect(fetchDocument).toHaveBeenCalledWith(statusPath, expect.objectContaining({ method: 'DELETE' }));
  expect(await view.findByText('Document deleted and original PDF removed.', {}, { timeout: 3000 }))
    .toBeInTheDocument();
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
  expect(await view.findByText('This document is unavailable.')).toBeInTheDocument();
  expect(await view.findByText('Original PDF cleanup is pending.')).toBeInTheDocument();
  await waitFor(() => expect(fetchDocument.mock.calls.filter(([path]) => path === deletionPath))
    .toHaveLength(1));

  fireEvent.click(view.getByRole('link', { name: 'other.pdf' }));
  expect(await view.findByText('2 pages extracted')).toBeInTheDocument();
  cleanupComplete = true;
  window.history.back();
  expect(await view.findByText('Document deleted and original PDF removed.')).toBeInTheDocument();
  expect(view.getByText('This document is unavailable.')).toBeInTheDocument();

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
  expect(view.getByText('This document is unavailable.')).toBeInTheDocument();
  expect(fetchDocument.mock.calls.filter(([path]) => path === deletionPath)).toHaveLength(1);
});

test('uploads a PDF, follows its persisted status, and preserves the link', async () => {
  let uploaded = false;
  let statusChecks = 0;
  const completed = { ...document, status: 'completed', attempts: 1, page_count: 2 };
  const statuses = [
    { ...document, status: 'processing', attempts: 1 },
    { ...completed, index: { status: 'pending', attempts: 0 } },
    { ...completed, index: { status: 'pending', attempts: 1 } },
    { ...completed, index: { status: 'processing', attempts: 2 } },
    { ...completed, index: { status: 'ready', attempts: 2 } },
  ];
  const fetchDocument = stubDocuments((path, init) => {
    if (init.method === 'POST') {
      uploaded = true;
      return Response.json({ ...document, status: 'pending' }, { status: 202 });
    }
    if (path === statusPath) {
      return Response.json(statuses[statusChecks++]);
    }
    return Response.json({
      items: uploaded ? [statuses[0]] : [],
      next_cursor: null,
    });
  });

  const { artifact } = await captureArtifact(
    async () => {
      const view = renderDocuments();
      fireEvent.change(view.getByLabelText('PDF file'), {
        target: {
          files: [
            new File(['pdf fixture'], 'sample.pdf', {
              type: 'application/pdf',
            }),
          ],
        },
      });
      fireEvent.submit(view.getByRole('form', { name: 'Upload a PDF' }));

      const status = await view.findByRole('region', { name: 'Processing status' });
      expect(await within(status).findByText('Extracting text')).toBeInTheDocument();
      expect(
        await within(status).findByText('2 pages extracted', {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(new URL(window.location.href).searchParams.get('document')).toBe(
        id,
      );
      const collection = view.getByRole('region', { name: 'Saved documents' });
      expect(await within(collection).findByRole('link', { name: 'sample.pdf' }))
        .toBeInTheDocument();
      for (const label of ['Queued for indexing', 'Queued for indexing · Waiting to retry', 'Preparing for search', 'Ready for questions']) {
        expect(await within(status).findByText(label, {}, { timeout: 3000 })).toBeInTheDocument();
        expect(await within(collection).findByText(label)).toBeInTheDocument();
      }
      expect(within(status).getByRole('link', { name: 'Open Ask' })).toHaveAttribute('href', '/ask');
      expect(fetchDocument.mock.calls.filter(([path]) => path === statusPath))
        .toHaveLength(statuses.length);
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
  expect(await within(collection).findByText('Ready for questions', {}, { timeout: 3000 })).toBeInTheDocument();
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
  expect(await within(library).findByText('Ready for questions')).toBeInTheDocument();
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
  expect(await view.findByText('Ready for questions · Stale')).toBeInTheDocument();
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
  expect(view.getByRole('link', { name: 'Open PDF preview' })).toHaveAttribute('href', `/documents/${id}/pages/1`);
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
        ? { ...failedDocument, failure_notification_confirmed: check === 2 }
        : completed);
    }
    return Response.json({ items: [failedDocument], next_cursor: null });
  });

  const view = renderDocuments();
  expect(await view.findByText('Waiting for the failure notification to be confirmed.'))
    .toBeInTheDocument();
  fireEvent.click(view.getByRole('button', { name: 'Check status again' }));
  const replay = await view.findByRole('button', { name: 'Replay extraction' });
  expect(view.getByText('Replaying this PDF will likely fail again.')).toBeInTheDocument();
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
      if (!replayed) return Response.json(failedDocument);
      if (!finished) return Response.json({ ...document, status: 'pending' });
      return Response.json({ ...document, status: 'completed', page_count: 1 });
    }
    const otherCompleted = { ...other, status: 'completed', page_count: 2 };
    if (path.endsWith(otherId)) return Response.json(otherCompleted);
    return Response.json({ items: [failedDocument, otherCompleted], next_cursor: null });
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
      if (statusChecks === 1) return Response.json(failedDocument);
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
  finishPage(Response.json({ items: [failedDocument], next_cursor: null }));

  const collection = view.getByRole('region', { name: 'Saved documents' });
  expect(await within(collection).findByText('Index unavailable')).toBeInTheDocument();
});
