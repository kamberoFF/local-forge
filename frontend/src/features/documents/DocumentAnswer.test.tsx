import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { cleanup, fireEvent, render, waitFor, within } from '@solidjs/testing-library';
import { IDBFactory, IDBObjectStore } from 'fake-indexeddb';
import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest';

import App from '../../App';
import { openHistory } from '../chat/history';
import { isDocumentId } from './api';
import type { DocumentScope } from './document-scope';

const documentId = '452f9921-9ca2-4faf-b803-ae31c8b81f18';
const citation = {
  chunk_id: '5ed8cf6c-cb72-4dae-a25d-333e70b4891c',
  document_id: documentId,
  filename: '<img src=x onerror=alert(1)>.pdf',
  page_number: 2,
  start_offset: 0,
  end_offset: 40,
};
const paragraph = {
  type: 'paragraph',
  text: 'The café opens at nine. <a href="https://example.test">Link</a>',
  citations: [citation],
};
const nextParagraph = {
  type: 'paragraph',
  text: 'The library opens at ten.',
  citations: [
    { ...citation, chunk_id: '6fda5c60-f81f-403d-aebf-da166e465281', filename: null, page_number: 3 },
    { ...citation, href: 'https://example.test/forged' },
  ],
};
const answered = { type: 'done', outcome: 'answered' };
const sourcePath = `/documents/${documentId}/pages/2`;
const pageTextPath = `/api${sourcePath}/text`;
const sourceText = '😀 head\n<b>evidence</b>\n  after  \n';

function stubPageText() {
  vi.stubGlobal('URL', Object.assign(class extends URL {}, {
    createObjectURL: () => 'blob:plain-preview',
    revokeObjectURL: vi.fn(),
  }));
  return stubApi((path) => {
    if (path === pageTextPath) return Response.json({ page_number: 2, text: sourceText });
    return new Response('plain raster', { headers: { 'Content-Type': 'image/png' } });
  });
}

function answerStream() {
  const stream = new TransformStream<Uint8Array, Uint8Array>();
  const writer = stream.writable.getWriter();
  const response = new Response(stream.readable, {
    headers: { 'Content-Type': 'application/x-ndjson' },
  });
  return {
    response,
    write(value: unknown) {
      return writer.write(new TextEncoder().encode(`${JSON.stringify(value)}\n`));
    },
    writeBytes(value: Uint8Array) {
      return writer.write(value);
    },
    close: () => writer.close(),
  };
}

function stubApi(
  request: (path: string, init: RequestInit) => Response | Promise<Response>,
  readiness = () => Response.json({ status: 'ready' }),
) {
  const fetchDocument = vi.fn(async (path: string, init: RequestInit) =>
    path === '/api/documents/readiness' ? readiness() : request(path, init));
  vi.stubGlobal('fetch', fetchDocument);
  return fetchDocument;
}

function renderApp(path = '/ask') {
  window.history.replaceState(null, '', path);
  return render(() => <App />);
}

async function ask(view: ReturnType<typeof renderApp>, question: string) {
  fireEvent.input(await view.findByRole('textbox', { name: 'Question' }), {
    target: { value: question },
  });
  const submit = view.getByRole('button', { name: 'Send' });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
}

const readyPdf = {
  document_id: documentId,
  filename: '<img src=x onerror=alert(1)>.pdf',
  status: 'completed',
  attempts: 1,
  page_count: 2,
  index: { status: 'ready', attempts: 1 },
};
const otherPdf = { ...readyPdf, document_id: '54ab53f9-6cd7-4665-90a2-4f86a0300745', filename: 'Second.pdf' };
const manyPdfs = Array.from({ length: 21 }, (_, index) => ({
  ...readyPdf,
  document_id: `54ab53f9-6cd7-4665-90a2-${String(index).padStart(12, '0')}`,
  filename: `Ready PDF ${index + 1}.pdf`,
}));

async function openScope(view: ReturnType<typeof renderApp>, name = /^PDF scope, /) {
  const trigger = await view.findByRole('button', { name });
  await waitFor(() => expect(trigger).toBeEnabled());
  fireEvent.click(trigger);
  return within(await view.findByRole('dialog', { name: 'Choose PDFs to ask' }));
}

async function choosePdfs(view: ReturnType<typeof renderApp>, filenames: readonly string[]) {
  const dialog = await openScope(view);
  for (const filename of filenames) {
    const checkbox = await dialog.findByRole('checkbox', { name: filename });
    fireEvent.click(checkbox);
    await waitFor(() => expect(checkbox).toBeChecked());
  }
  const apply = dialog.getByRole('button', { name: 'Use selected PDFs' });
  await waitFor(() => expect(apply).toBeEnabled());
  fireEvent.click(apply);
  await waitFor(() => expect(view.queryByRole('dialog', { name: 'Choose PDFs to ask' })).toBeNull());
}

async function chooseAllPdfs(view: ReturnType<typeof renderApp>) {
  fireEvent.click((await openScope(view)).getByRole('button', { name: 'Use all indexed PDFs' }));
  await view.findByRole('button', { name: 'PDF scope, All indexed PDFs' });
}

test('keeps follow-ups within contiguous turns in the same set and retries using the saved scope', async () => {
  const fetchDocument = stubApi((path, init) => {
    if (path === '/api/documents') return Response.json({ items: [readyPdf, otherPdf], next_cursor: null });
    if (init.body === JSON.stringify({ question: 'Switch to all' })) return Response.json({}, { status: 503 });
    const records = [paragraph, answered].map((record) => JSON.stringify(record)).join('\n') + '\n';
    return new Response(records, { headers: { 'Content-Type': 'application/x-ndjson' } });
  });
  const view = renderApp();
  await choosePdfs(view, [readyPdf.filename, otherPdf.filename]);
  await ask(view, 'Two PDFs');
  const first = within(view.getByRole('article', { name: 'Two PDFs' }));
  await first.findByText('Answer complete.');
  expect(first.getByText(/PDF scope/)).toHaveTextContent(readyPdf.filename);
  expect(first.getByText(/PDF scope/)).toHaveTextContent(otherPdf.filename);

  await chooseAllPdfs(view);
  await choosePdfs(view, [otherPdf.filename, readyPdf.filename]);
  await ask(view, 'Same two PDFs');
  const second = within(view.getByRole('article', { name: 'Same two PDFs' }));
  await second.findByText('Answer complete.');
  await chooseAllPdfs(view);
  await ask(view, 'Switch to all');
  await within(view.getByRole('article', { name: 'Switch to all' })).findByRole('alert');
  await choosePdfs(view, [readyPdf.filename, otherPdf.filename]);
  await ask(view, 'Two PDFs after intervening turn');
  await within(view.getByRole('article', { name: 'Two PDFs after intervening turn' })).findByText('Answer complete.');

  view.unmount();
  const restored = renderApp();
  expect(await restored.findByRole('button', { name: 'PDF scope, 2 selected PDFs' })).toBeEnabled();
  const restoredSecond = within(restored.getByRole('article', { name: 'Same two PDFs' }));
  expect(restoredSecond.getByText(/PDF scope/)).toHaveTextContent(otherPdf.filename);
  fireEvent.click(within(restored.getByRole('article', { name: 'Switch to all' })).getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(fetchDocument.mock.calls.filter(([path]) => path === '/api/documents/ask')).toHaveLength(5));
  const bodies = fetchDocument.mock.calls.filter(([path]) => path === '/api/documents/ask')
    .map(([, init]) => JSON.parse(String(init.body)));
  expect(bodies).toEqual([
    { question: 'Two PDFs', document_ids: [documentId, otherPdf.document_id] },
    {
      question: 'Same two PDFs',
      document_ids: [otherPdf.document_id, documentId],
      history: [
        { role: 'user', content: 'Two PDFs' },
        { role: 'assistant', content: paragraph.text },
      ],
    },
    { question: 'Switch to all' },
    { question: 'Two PDFs after intervening turn', document_ids: [documentId, otherPdf.document_id] },
    { question: 'Switch to all' },
  ]);
});

test('restores a legacy Ask PDFs turn as all indexed PDFs and uses it in an all-library follow-up', async () => {
  const storage = await openHistory();
  await storage.create({
    id: 'legacy-chat', mode: 'pdfs', title: 'Legacy chat', updatedAt: 1,
    turns: [{ id: 'legacy-turn', attemptId: 'legacy-turn', question: 'Old question', outcome: 'answered',
      paragraphs: [{ text: 'Old answer.', citations: [] }] }],
  });
  storage.close();
  const fetchDocument = stubApi(() => Response.json({}, { status: 503 }));
  const view = renderApp();
  expect(await view.findByRole('button', { name: 'PDF scope, All indexed PDFs' })).toBeInTheDocument();
  const turn = within(await view.findByRole('article', { name: 'Old question' }));
  expect(turn.getByText(/PDF scope/)).toHaveTextContent('All indexed PDFs');
  await ask(view, 'A legacy follow-up');
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/documents/ask', expect.objectContaining({
    body: JSON.stringify({
      question: 'A legacy follow-up',
      history: [
        { role: 'user', content: 'Old question' },
        { role: 'assistant', content: 'Old answer.' },
      ],
    }),
  })));
});

test('preserves a selected turn and its partial answer when the scope becomes unavailable', async () => {
  const stream = answerStream();
  let unavailable = false;
  const fetchDocument = stubApi((path, init) => {
    if (path === '/api/documents') {
      return Response.json({ items: unavailable ? [otherPdf] : [readyPdf, otherPdf], next_cursor: null });
    }
    return init.body === JSON.stringify({ question: 'Question for one PDF', document_ids: [documentId] })
      ? stream.response : Response.json({}, { status: 503 });
  });
  const view = renderApp();
  await choosePdfs(view, [readyPdf.filename]);
  await ask(view, 'Question for one PDF');
  await stream.write(paragraph);
  await view.findByText(paragraph.text);
  await chooseAllPdfs(view);
  unavailable = true;
  await stream.write({ type: 'error', code: 'scope_unavailable', message: 'Private server detail' });
  const turn = within(view.getByRole('article', { name: 'Question for one PDF' }));
  expect(await turn.findByRole('alert')).toHaveTextContent('Your selected PDFs are unavailable.');
  expect(turn.getByText(paragraph.text)).toBeInTheDocument();
  expect(turn.getByText(/PDF scope/)).toHaveTextContent(readyPdf.filename);
  expect(view.queryByText('Private server detail')).toBeNull();
  expect(view.getByRole('button', { name: 'PDF scope, All indexed PDFs' })).toBeInTheDocument();

  fireEvent.click(turn.getByRole('button', { name: 'Refresh library and choose PDFs' }));
  const updated = within(await view.findByRole('dialog', { name: 'Choose PDFs to ask' }));
  const checkbox = await updated.findByRole('checkbox', { name: otherPdf.filename });
  expect(updated.queryByRole('checkbox', { name: readyPdf.filename })).toBeNull();
  fireEvent.click(checkbox);
  const apply = updated.getByRole('button', { name: 'Use selected PDFs' });
  await waitFor(() => expect(apply).toBeEnabled());
  fireEvent.click(apply);
  await waitFor(() => expect(view.queryByRole('dialog', { name: 'Choose PDFs to ask' })).toBeNull());
  await ask(view, 'New turn with a different PDF');
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/documents/ask', expect.objectContaining({
    body: JSON.stringify({ question: 'New turn with a different PDF', document_ids: [otherPdf.document_id] }),
  })));
  await within(view.getByRole('article', { name: 'New turn with a different PDF' })).findByRole('alert');

  view.unmount();
  const restored = renderApp();
  const saved = within(await restored.findByRole('article', { name: 'Question for one PDF' }));
  expect(saved.getByRole('alert')).toHaveTextContent('Your selected PDFs are unavailable.');
  expect(saved.getByText(paragraph.text)).toBeInTheDocument();
  expect(saved.getByText(/PDF scope/)).toHaveTextContent(readyPdf.filename);
});

test('submits and retries saved selections when no PDFs remain ready', async () => {
  if (!isDocumentId(documentId)) throw new Error('Expected a valid PDF fixture ID');
  const scope = {
    kind: 'selected', documents: [{ document_id: documentId, filename: readyPdf.filename }],
  } satisfies DocumentScope;
  const storage = await openHistory();
  await storage.create({
    id: 'stale-scope-chat', title: 'Stale scope', mode: 'pdfs', updatedAt: 1,
    turns: [
      { id: 'all-turn', attemptId: 'all-turn', question: 'All PDFs question', paragraphs: [], outcome: 'failed' },
      { id: 'selected-turn', attemptId: 'selected-turn', question: 'Earlier selected question', scope, paragraphs: [], outcome: 'failed' },
    ],
  });
  storage.close();
  const fetchDocument = stubApi(
    (path) => path === '/api/documents'
      ? Response.json({ items: [], next_cursor: null })
      : Response.json({ code: 'scope_unavailable' }, { status: 409 }),
    () => Response.json({ status: 'empty' }),
  );

  const view = renderApp();
  await view.findByText('Upload a PDF to ask questions.');
  const unscoped = within(await view.findByRole('article', { name: 'All PDFs question' }));
  expect(unscoped.getByRole('button', { name: 'Retry' })).toBeDisabled();
  await view.findByRole('button', { name: 'PDF scope, 1 selected PDF' });
  await ask(view, 'New selected question');
  const submitted = within(await view.findByRole('article', { name: 'New selected question' }));
  expect(await submitted.findByRole('alert')).toHaveTextContent('Your selected PDFs are unavailable.');
  expect(submitted.getByText(/PDF scope/)).toHaveTextContent(readyPdf.filename);

  await chooseAllPdfs(view);
  fireEvent.input(view.getByRole('textbox', { name: 'Question' }), { target: { value: 'A new question' } });
  expect(view.getByRole('button', { name: 'Send' })).toBeDisabled();
  const scoped = within(view.getByRole('article', { name: 'Earlier selected question' }));
  const retry = scoped.getByRole('button', { name: 'Retry' });
  expect(retry).toBeEnabled();
  fireEvent.click(retry);
  await waitFor(() => expect(scoped.getByRole('alert')).toHaveTextContent('Your selected PDFs are unavailable.'));
  expect(fetchDocument.mock.calls.filter(([path]) => path === '/api/documents/ask').map(([, init]) => init.body)).toEqual([
    JSON.stringify({ question: 'New selected question', document_ids: [documentId] }),
    JSON.stringify({ question: 'Earlier selected question', document_ids: [documentId] }),
  ]);
});

test.each([
  { filename: 'Shared.pdf', label: 'Shared.pdf' },
  { filename: null, label: 'Uploaded PDF' },
])('distinguishes ready PDFs labeled $label and saves the chosen identity', async ({ filename, label }) => {
  const duplicates = [{ ...readyPdf, filename }, { ...otherPdf, filename }];
  const fetchDocument = stubApi((path) => {
    if (path === '/api/documents') return Response.json({ items: [duplicates[0]], next_cursor: 'older' });
    if (path === '/api/documents?cursor=older') return Response.json({ items: [duplicates[1]], next_cursor: null });
    return Response.json({}, { status: 503 });
  });
  const view = renderApp();
  const dialog = await openScope(view);
  fireEvent.click(await dialog.findByRole('button', { name: 'Load more PDFs' }));
  await waitFor(() => expect(dialog.getAllByRole('checkbox')).toHaveLength(2));
  const firstLabel = label + ' (' + readyPdf.document_id + ')';
  const secondLabel = label + ' (' + otherPdf.document_id + ')';
  const first = dialog.getByRole('checkbox', { name: firstLabel });
  const second = dialog.getByRole('checkbox', { name: secondLabel });
  expect(dialog.getByText(firstLabel)).toBeVisible();
  expect(dialog.getByText(secondLabel)).toBeVisible();
  fireEvent.click(second);
  await waitFor(() => expect(second).toBeChecked());
  expect(first).not.toBeChecked();
  fireEvent.click(dialog.getByRole('button', { name: 'Use selected PDFs' }));
  await waitFor(() => expect(view.queryByRole('dialog', { name: 'Choose PDFs to ask' })).toBeNull());
  expect(view.getByText(secondLabel)).toBeVisible();

  await ask(view, 'Question about the second copy');
  await view.findByRole('alert');
  expect(fetchDocument).toHaveBeenCalledWith('/api/documents/ask', expect.objectContaining({
    body: JSON.stringify({ question: 'Question about the second copy', document_ids: [otherPdf.document_id] }),
  }));
  view.unmount();
  const restored = renderApp();
  const saved = within(await restored.findByRole('article', { name: 'Question about the second copy' }));
  expect(saved.getByText(/PDF scope/)).toHaveTextContent(secondLabel);
  expect(restored.getByText(secondLabel)).toBeVisible();
});

test.each(['scope_unavailable', 'another_error'])('recognizes the conflict code %s', async (code) => {
  stubApi((path) => path === '/api/documents'
    ? Response.json({ items: [readyPdf], next_cursor: null })
    : Response.json({ detail: 'Private server detail', code }, { status: 409 }));
  const view = renderApp();
  await choosePdfs(view, [readyPdf.filename]);
  await ask(view, 'Unavailable PDF');
  expect(await view.findByRole('alert')).toHaveTextContent(
    code === 'scope_unavailable' ? 'Your selected PDFs are unavailable.' : 'Could not start an answer.',
  );
});

test('selects a ready PDF beyond an empty page and sends its ID', async () => {
  const fetchDocument = stubApi((path) => {
    if (path === '/api/documents') {
      return Response.json({
        items: [{ ...readyPdf, status: 'processing', filename: 'Still processing.pdf' }],
        next_cursor: 'older',
      });
    }
    if (path === '/api/documents?cursor=older') {
      return Response.json({ items: [readyPdf], next_cursor: null });
    }
    return Response.json({}, { status: 503 });
  });
  const view = renderApp();
  const trigger = await view.findByRole('button', { name: 'PDF scope, All indexed PDFs' });
  await waitFor(() => expect(trigger).toBeEnabled());
  trigger.focus();
  fireEvent.click(trigger);
  const dialog = within(await view.findByRole('dialog', { name: 'Choose PDFs to ask' }));
  expect(dialog.getByRole('heading', { name: 'Choose PDFs to ask' })).toHaveFocus();
  expect(dialog.queryByRole('checkbox', { name: 'Still processing.pdf' })).toBeNull();
  const more = await dialog.findByRole('button', { name: 'Load more PDFs' });
  more.focus();
  fireEvent.click(more);
  const choice = await dialog.findByRole('checkbox', { name: readyPdf.filename });
  await waitFor(() => expect(choice).toHaveFocus());
  fireEvent.click(choice);
  expect(view.container.querySelector('img')).toBeNull();
  const apply = dialog.getByRole('button', { name: 'Use selected PDFs' });
  await waitFor(() => expect(apply).toBeEnabled());
  fireEvent.click(apply);
  await waitFor(() => expect(trigger).toHaveAccessibleName('PDF scope, 1 selected PDF'));
  expect(trigger).toHaveFocus();
  await ask(view, 'Question for a selected PDF');
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/documents/ask', expect.objectContaining({
    body: JSON.stringify({ question: 'Question for a selected PDF', document_ids: [documentId] }),
  })));
});

test('shows the selected count in a library of three ready PDFs', async () => {
  stubApi(() => Response.json({ items: manyPdfs.slice(0, 3), next_cursor: null }));
  const dialog = await openScope(renderApp());
  const checkboxes = await dialog.findAllByRole('checkbox');
  expect(checkboxes).toHaveLength(3);
  const selection = dialog.getByRole('status');
  expect(selection.textContent).toBe('0 PDFs selected');
  for (const [index, checkbox] of checkboxes.entries()) {
    fireEvent.click(checkbox);
    const count = index + 1;
    await waitFor(() => expect(selection.textContent).toBe(count === 1 ? '1 PDF selected' : `${count} PDFs selected`));
  }
});

test('shows loading and retry feedback, limits selection to 20 PDFs, and cancels without applying', async () => {
  const delayed = Promise.withResolvers<Response>();
  let requested = false;
  stubApi(() => {
    if (!requested) {
      requested = true;
      return delayed.promise;
    }
    return Response.json({ items: manyPdfs, next_cursor: null });
  });
  const view = renderApp();
  const trigger = await view.findByRole('button', { name: 'PDF scope, All indexed PDFs' });
  const dialog = await openScope(view);
  expect(dialog.getByText('Loading ready PDFs…')).toHaveAttribute('role', 'status');
  delayed.resolve(Response.json({}, { status: 503 }));
  expect(await dialog.findByRole('alert')).toHaveTextContent('Could not load ready PDFs.');
  fireEvent.click(dialog.getByRole('button', { name: 'Retry loading PDFs' }));
  const checkboxes = await dialog.findAllByRole('checkbox');
  expect(checkboxes).toHaveLength(21);
  for (const checkbox of checkboxes.slice(0, 20)) {
    fireEvent.click(checkbox);
    await waitFor(() => expect(checkbox).toBeChecked());
  }
  expect(dialog.getByText('You can select up to 20 PDFs per question.')).toBeInTheDocument();
  expect(dialog.getByRole('status')).toHaveTextContent(/^20 PDFs selected$/);
  expect(checkboxes[20]).toBeDisabled();
  fireEvent.click(checkboxes[0]);
  await waitFor(() => expect(checkboxes[20]).toBeEnabled());
  const modal = view.getByRole('dialog', { name: 'Choose PDFs to ask' });
  fireEvent(modal, new Event('cancel', { cancelable: true }));
  await waitFor(() => expect(modal).not.toBeInTheDocument());
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAccessibleName('PDF scope, All indexed PDFs');
});

test('ignores an older page arriving after dismissing and reopening the picker', async () => {
  const delayed = Promise.withResolvers<Response>();
  let catalogReads = 0;
  const requests = stubApi((path) => {
    if (path === '/api/documents?cursor=stale-page') return delayed.promise;
    if (++catalogReads === 1) return Response.json({ items: [], next_cursor: 'stale-page' });
    return Response.json({ items: [otherPdf], next_cursor: null });
  });
  const view = renderApp();
  const first = await openScope(view);
  fireEvent.click(await first.findByRole('button', { name: 'Load more PDFs' }));
  await waitFor(() => expect(requests).toHaveBeenCalledWith('/api/documents?cursor=stale-page', expect.anything()));
  fireEvent.click(first.getByRole('button', { name: 'Cancel' }));
  const reopen = await openScope(view);
  expect(await reopen.findByRole('checkbox', { name: otherPdf.filename })).toBeInTheDocument();
  const staleResponse = Response.json({ items: [readyPdf], next_cursor: null });
  const read = vi.spyOn(staleResponse, 'json');
  delayed.resolve(staleResponse);
  await waitFor(() => expect(read).toHaveBeenCalledOnce());
  expect(reopen.queryByRole('checkbox', { name: readyPdf.filename })).toBeNull();
  const olderRequest = requests.mock.calls.find(([path]) => path === '/api/documents?cursor=stale-page');
  expect(olderRequest?.[1]?.signal?.aborted).toBe(true);
});

test('budgets a scoped retry using the saved selection and newest eligible prior turn', async () => {
  const fetchDocument = stubApi(() => Response.json({}, { status: 503 }));
  const documents = manyPdfs.slice(0, 20).flatMap(({ document_id, filename }) =>
    isDocumentId(document_id) ? [{ document_id, filename }] : []);
  const [first, ...remaining] = documents;
  if (!first) throw new Error('Expected a ready PDF fixture');
  const scope = { kind: 'selected', documents: [first, ...remaining] } satisfies DocumentScope;
  const escaped = '"'.repeat(767);
  const paragraphs = [{ text: escaped + 'A', citations: [] }];
  const storage = await openHistory();
  await storage.create({
    id: 'budget-chat', title: 'Budget chat', mode: 'pdfs', updatedAt: 1,
    turns: [
      { id: 'older', attemptId: 'older', question: escaped + '1', scope, paragraphs, outcome: 'answered' },
      { id: 'recent', attemptId: 'recent', question: escaped + '2', scope, paragraphs, outcome: 'answered' },
      { id: 'retry', attemptId: 'retry', question: escaped + '3', scope, paragraphs: [], outcome: 'failed' },
      { id: 'all', attemptId: 'all', question: 'Subsequent all-library question', paragraphs, outcome: 'answered' },
    ],
  });
  storage.close();
  const view = renderApp();
  const retryTurn = within(await view.findByRole('article', { name: escaped + '3' }));
  expect(view.getByRole('button', { name: 'PDF scope, All indexed PDFs' })).toBeInTheDocument();
  const retry = retryTurn.getByRole('button', { name: 'Retry' });
  await waitFor(() => expect(retry).toBeEnabled());
  fireEvent.click(retry);
  const body = JSON.stringify({
    question: escaped + '3',
    document_ids: manyPdfs.slice(0, 20).map(({ document_id }) => document_id),
    history: [
      { role: 'user', content: escaped + '2' },
      { role: 'assistant', content: escaped + 'A' },
    ],
  });
  expect(new TextEncoder().encode(body).length).toBeLessThanOrEqual(8192);
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/documents/ask', expect.objectContaining({ body })));
});

test('sends completed preceding turns for follow-ups and retries only', async () => {
  const first = answerStream();
  const interrupted = answerStream();
  const later = answerStream();
  const retry = answerStream();
  const attempts = [first.response, interrupted.response, later.response, retry.response];
  const fetchDocument = stubApi(() => attempts.shift() ?? Response.error());
  const view = renderApp();

  await ask(view, 'What are the two deadlines?');
  await first.write({ ...paragraph, text: 'Filing is May 1. Renewal is June 30.' });
  await first.write(answered);
  await view.findByText('Answer complete.');

  await ask(view, 'What about the second?');
  await interrupted.write({ type: 'progress', stage: 'resolving' });
  await view.findByRole('progressbar', { name: 'Resolving the follow-up…' });
  await interrupted.write({ type: 'progress', stage: 'retrieving' });
  await view.findByRole('progressbar', { name: 'Retrieving PDF passages…' });
  fireEvent.click(view.getByRole('button', { name: 'Stop' }));
  await view.findByText('Answer stopped.');

  await ask(view, 'What about next year?');
  await later.write({ ...paragraph, text: 'A later answer.' });
  await later.write(answered);
  await waitFor(() => expect(view.getAllByText('Answer complete.')).toHaveLength(2));

  const middle = within(view.getByRole('article', { name: 'What about the second?' }));
  fireEvent.click(middle.getByRole('button', { name: 'Retry' }));
  await retry.write({ ...paragraph, text: 'Renewal is June 30.' });
  await retry.write(answered);
  await middle.findByText('Answer complete.');

  const bodies = fetchDocument.mock.calls.filter(([path]) => path === '/api/documents/ask')
    .map(([, init]) => JSON.parse(String(init.body)));
  const history = [
    { role: 'user', content: 'What are the two deadlines?' },
    { role: 'assistant', content: 'Filing is May 1. Renewal is June 30.' },
  ];
  expect(bodies).toEqual([
    { question: 'What are the two deadlines?' },
    { question: 'What about the second?', history },
    { question: 'What about next year?', history },
    { question: 'What about the second?', history },
  ]);
});

beforeEach(() => vi.stubGlobal('indexedDB', new IDBFactory()));

const missingModalMethods = typeof HTMLDialogElement.prototype.showModal !== 'function';
beforeAll(() => {
  if (!missingModalMethods) return;
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
  });
});
afterAll(() => {
  if (!missingModalMethods) return;
  Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  Reflect.deleteProperty(HTMLDialogElement.prototype, 'close');
});

afterEach(() => {
  cleanup();
  window.history.replaceState(null, '', '/');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('gates Ask PDFs on library readiness and marks the last status stale after a failed check', async () => {
  const statuses = ['empty', 'preparing', 'needs_attention', 'ready'];
  const fetchDocument = stubApi(
    () => Response.json({}, { status: 404 }),
    () => {
      const status = statuses.shift();
      return status ? Response.json({ status }) : Response.json({}, { status: 503 });
    },
  );
  const view = renderApp();
  const submit = await view.findByRole('button', { name: 'Send' });
  fireEvent.input(view.getByRole('textbox', { name: 'Question' }), { target: { value: 'Check readiness' } });
  await view.findByRole('button', { name: 'Upload a PDF' });
  expect(submit).toBeDisabled();
  expect(await view.findByText('PDFs are being prepared for search.', {}, { timeout: 6500 })).toBeInTheDocument();
  expect(submit).toBeDisabled();
  expect(await view.findByText('Your PDFs need attention before they can answer questions.', {}, { timeout: 3000 })).toBeInTheDocument();
  expect(submit).toBeDisabled();
  await waitFor(() => expect(submit).toBeEnabled(), { timeout: 6500 });
  const retry = await view.findByRole('button', { name: 'Retry readiness check' }, { timeout: 6500 });
  expect(view.getByText('Last known readiness is stale.')).toBeInTheDocument();
  expect(submit).toBeDisabled();
  statuses.push('ready');
  fireEvent.click(retry);
  await waitFor(() => expect(submit).toBeEnabled());
  expect(fetchDocument.mock.calls.every(([path]) => path === '/api/documents/readiness')).toBe(true);
}, 25_000);

test('opens the upload dialog from the empty Ask PDFs screen', async () => {
  stubApi(() => Response.json({ max_upload_bytes: 4096, max_pages: 10 }), () => Response.json({ status: 'empty' }));
  const view = renderApp();
  const upload = await view.findByRole('button', { name: 'Upload a PDF' });
  upload.focus();
  fireEvent.click(upload);
  const dialog = within(await view.findByRole('dialog', { name: 'Upload a PDF' }));
  expect(dialog.getByLabelText('PDF file')).toBeVisible();
  fireEvent.click(dialog.getByRole('button', { name: 'Close' }));
  expect(upload).toHaveFocus();
  expect(window.location.pathname).toBe('/ask');
});

test('renders each complete cited paragraph during streaming and keeps labels inert', async () => {
  const narrowed = { ...citation, highlight_start_offset: 6, highlight_end_offset: 21 };
  const stream = answerStream();
  const fetchDocument = stubApi(() => stream.response);
  const view = renderApp();
  await view.findByRole('textbox', { name: 'Question' });
  const { artifact } = await captureArtifact(
    async () => {
      await ask(view, '  When does the café open?  ');
      await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/documents/ask', expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ question: 'When does the café open?' }),
      })));

      const bytes = new TextEncoder().encode(`${JSON.stringify({ ...paragraph, citations: [narrowed] })}\n`);
      const split = bytes.indexOf(0xc3) + 1;
      await stream.writeBytes(bytes.slice(0, split));
      expect(view.queryByText(paragraph.text)).toBeNull();
      await stream.writeBytes(bytes.slice(split));

      expect(await view.findByText(paragraph.text)).toBeInTheDocument();
      const link = view.getByRole('link', { name: `[1] ${citation.filename} · Page 2` });
      expect(link).toHaveTextContent('[1]');
      expect(link).toHaveAttribute('href', `/documents/${documentId}/pages/2?start=6&end=21`);
      await stream.write({ ...nextParagraph, citations: [
        { ...nextParagraph.citations[0], highlight_start_offset: -1, highlight_end_offset: 20 },
        { ...nextParagraph.citations[1], ...narrowed },
      ] });
      expect(await view.findByText(nextParagraph.text)).toBeInTheDocument();
      const newSource = view.getByRole('link', { name: '[2] Uploaded PDF · Page 3' });
      expect(newSource).toHaveTextContent('[2]');
      expect(newSource).toHaveAttribute('href', `/documents/${documentId}/pages/3?start=0&end=40`);
      const repeatedLinks = view.getAllByRole('link', { name: `[1] ${citation.filename} · Page 2` });
      expect(repeatedLinks).toHaveLength(2);
      for (const repeatedLink of repeatedLinks) {
        expect(repeatedLink).toHaveTextContent('[1]');
        expect(repeatedLink).toHaveAttribute('href', `/documents/${documentId}/pages/2?start=6&end=21`);
      }
      expect(view.queryByRole('link', { name: 'Link' })).toBeNull();
      expect(view.queryByRole('img')).toBeNull();
      expect(view.getByRole('button', { name: 'Stop' })).toBeInTheDocument();

      await stream.write(answered);
      expect(await view.findByText('Answer complete.')).toBeInTheDocument();
    },
    { scenario: 'streamed-document-answer' },
  );
  expectNoDiagnostics(artifact);
});

test('opens a streamed citation beside its answer and returns focus after closing', async () => {
  const stream = answerStream();
  const preview = Promise.withResolvers<Response>();
  const fetchDocument = stubApi((path) => {
    if (path === '/api/documents/ask') return stream.response;
    if (path === pageTextPath) return Response.json({ page_number: 2, text: sourceText });
    return preview.promise;
  });
  const view = renderApp();
  await ask(view, 'Where is the evidence?');
  await stream.write(paragraph);
  const citationName = `[1] ${citation.filename} · Page 2`;
  const link = await view.findByRole('link', { name: citationName });
  link.focus();
  fireEvent.click(link);
  const viewer = within(await view.findByRole('region', { name: `${citation.filename} · Page 2` }));
  const heading = viewer.getByRole('heading', { name: `${citation.filename} · Page 2` });
  expect(heading).toHaveFocus();
  expect(viewer.getByRole('status')).toHaveTextContent('Loading page preview…');
  preview.resolve(Response.json({}, { status: 404 }));
  expect(await viewer.findByRole('alert')).toHaveTextContent('Source unavailable.');
  expect(viewer.getByRole('link', { name: 'Open in new tab' }).getAttribute('href'))
    .toMatch(new RegExp(`^${sourcePath}\\?start=0&end=40#chat=[^&]+&citation=${link.id}$`));
  expect(fetchDocument.mock.calls.some(([path]) => path === `/api${sourcePath}/preview?start=0&end=40`)).toBe(true);

  await stream.write(nextParagraph);
  expect(await view.findByText(nextParagraph.text)).toBeInTheDocument();
  expect(heading).toHaveFocus();
  fireEvent.keyDown(heading, { key: 'Escape' });
  await waitFor(() => expect(view.getAllByRole('link', { name: citationName })[0]).toHaveFocus());
  expect(view.getByText(nextParagraph.text)).toBeInTheDocument();
  await stream.write(answered);
  expect(await view.findByText('Answer complete.')).toBeInTheDocument();
});

test('keeps a stopped answer and a later turn while retrying the older question in place', async () => {
  const first = answerStream();
  const second = answerStream();
  const retry = answerStream();
  const attempts = [first.response, second.response, Response.json({}, { status: 503 }), retry.response];
  const fetchDocument = stubApi(() => attempts.shift() ?? Response.error());
  const view = renderApp();
  await ask(view, 'First question');
  await first.write(paragraph);
  expect(await view.findByText(paragraph.text)).toBeInTheDocument();
  fireEvent.click(view.getByRole('button', { name: 'Stop' }));

  expect(fetchDocument.mock.calls.find(([path]) => path === '/api/documents/ask')?.[1].signal?.aborted).toBe(true);
  expect(await view.findByText('Answer stopped.')).toBeInTheDocument();
  expect(view.getByText(paragraph.text)).toBeInTheDocument();
  expect(view.getByRole('link', { name: `[1] ${citation.filename} · Page 2` })).toHaveTextContent('[1]');

  await ask(view, 'Second question');
  await second.write({ ...nextParagraph, text: 'A fresh answer.' });
  await first.write({ ...paragraph, text: 'A late paragraph.' }).catch(() => {});
  await second.write(answered);
  await view.findByText('Answer complete.');
  expect(view.getByText('A fresh answer.')).toBeInTheDocument();
  expect(view.getByRole('link', { name: '[1] Uploaded PDF · Page 3' })).toHaveTextContent('[1]');
  expect(view.getByText(paragraph.text)).toBeInTheDocument();
  expect(view.queryByText('A late paragraph.')).toBeNull();

  const older = within(view.getByRole('article', { name: 'First question' }));
  fireEvent.click(older.getByRole('button', { name: 'Retry' }));
  expect(await older.findByRole('alert')).toHaveTextContent('Could not start an answer.');
  expect(older.getByText(paragraph.text)).toBeInTheDocument();

  fireEvent.click(older.getByRole('button', { name: 'Retry' }));
  expect(older.getByText(paragraph.text)).toBeInTheDocument();
  await retry.write({ ...paragraph, text: 'Updated first answer.' });
  await retry.write(answered);
  expect(await older.findByText('Updated first answer.')).toBeInTheDocument();
  expect(older.queryByText(paragraph.text)).toBeNull();
  expect(view.getByText('A fresh answer.')).toBeInTheDocument();
  expect(fetchDocument.mock.calls.filter(([path]) => path === '/api/documents/ask').map(([, init]) => init.body))
    .toEqual(['First question', 'Second question', 'First question', 'First question'].map((question) => JSON.stringify({ question })));
});

test('keeps a pending request across navigation and lets the user return and stop it', async () => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
  const stream = answerStream();
  const fetchDocument = stubApi((path) =>
    path === '/api/documents/ask'
      ? stream.response
      : Response.json({ items: [], next_cursor: null }),
  );
  const view = renderApp();
  await ask(view, 'Leave during this request');
  await view.findByRole('progressbar', { name: 'Sending the question…' });
  fireEvent.click(view.getByRole('link', { name: 'Documents' }), { button: 0 });
  expect(await view.findByRole('heading', { name: 'Documents' })).toBeInTheDocument();
  expect(view.getByText('Leave during this request. Sending the question…')).toHaveAttribute('role', 'status');
  const signal = fetchDocument.mock.calls.find(([path]) => path === '/api/documents/ask')?.[1].signal;
  expect(signal?.aborted).toBe(false);
  fireEvent.click(view.getByRole('button', { name: 'New chat' }));
  expect(await view.findByRole('button', { name: 'Send' })).toBeDisabled();
  fireEvent.click(view.getByRole('button', { name: /Leave during this request.*Answering/ }));
  fireEvent.click(await view.findByRole('button', { name: 'Stop' }));
  expect(signal?.aborted).toBe(true);
  expect(await view.findByText('Answer stopped.')).toBeInTheDocument();
});

test('restores selected history, validated citations, and an interrupted turn while the API is unavailable', async () => {
  const stream = answerStream();
  const fetchDocument = stubApi(() => stream.response);
  const view = renderApp();
  await ask(view, 'Recovered question');
  await stream.write({ type: 'progress', stage: 'retrieving' });
  expect(await view.findByRole('progressbar', { name: 'Retrieving PDF passages…' })).toBeInTheDocument();
  await stream.write({ type: 'progress', stage: 'preparing' });
  expect(await view.findByRole('progressbar', { name: 'Preparing an answer…' })).toBeInTheDocument();
  await stream.write(paragraph);
  expect(await view.findByText(paragraph.text)).toBeInTheDocument();
  view.unmount();
  expect(fetchDocument.mock.calls.find(([path]) => path === '/api/documents/ask')?.[1].signal?.aborted).toBe(true);

  stubApi(() => Response.error(), () => Response.error());
  const restored = renderApp();
  expect(await restored.findByRole('heading', { name: 'Recovered question', level: 1 })).toBeInTheDocument();
  expect(await restored.findByText('Answer incomplete. The request was interrupted.')).toBeInTheDocument();
  expect(restored.getByText(paragraph.text)).toBeInTheDocument();
  expect(restored.getByRole('link', { name: `[1] ${citation.filename} · Page 2` }))
    .toHaveAttribute('href', `${sourcePath}?start=0&end=40`);
  expect(restored.getByRole('button', { name: 'Recovered question' })).toHaveAttribute('aria-current', 'true');
  expect(await restored.findByText('Could not check search readiness.')).toBeInTheDocument();
});

test('ignores a response that arrives after its turn has started a retry', async () => {
  const delayed = Promise.withResolvers<Response>();
  const retry = answerStream();
  const responses = [delayed.promise, retry.response];
  stubApi(() => responses.shift() ?? Response.error());
  const view = renderApp();
  await ask(view, 'Retry while waiting');
  await view.findByRole('progressbar', { name: 'Sending the question…' });
  fireEvent.click(view.getByRole('button', { name: 'Stop' }));
  fireEvent.click(await view.findByRole('button', { name: 'Retry' }));
  await retry.write({ ...paragraph, text: 'The current answer.' });
  const cancel = vi.fn();
  delayed.resolve(new Response(new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(`${JSON.stringify(paragraph)}\n`));
    },
    cancel,
  }), { headers: { 'Content-Type': 'application/x-ndjson' } }));
  await waitFor(() => expect(cancel).toHaveBeenCalledOnce());
  await retry.write(answered);
  expect(await view.findByText('Answer complete.')).toBeInTheDocument();
  expect(view.getByText('The current answer.')).toBeInTheDocument();
  expect(view.queryByText(paragraph.text)).toBeNull();
});

function openDeleteChat(view: ReturnType<typeof renderApp>) {
  fireEvent.click(view.getByRole('button', { name: /^Delete chat: / }));
  return view.findByRole('dialog', { name: 'Delete chat?' });
}

test('deleting an answering chat aborts it and removes its saved history', async () => {
  const stream = answerStream();
  const fetchDocument = stubApi(() => stream.response);
  const view = renderApp();
  await ask(view, 'Delete this chat');
  await stream.write(paragraph);
  expect(await view.findByText(paragraph.text)).toBeInTheDocument();
  const dialog = await openDeleteChat(view);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Delete chat' }));
  await waitFor(() => expect(view.queryByRole('button', { name: /^Delete this chat(?: Answering)?$/ })).toBeNull());
  expect(fetchDocument.mock.calls.find(([path]) => path === '/api/documents/ask')?.[1].signal?.aborted).toBe(true);
  view.unmount();

  const restored = renderApp();
  await waitFor(() => expect(restored.getByRole('button', { name: 'New chat' })).toBeEnabled());
  expect(restored.queryByRole('button', { name: /^Delete this chat(?: Answering)?$/ })).toBeNull();
  expect(restored.queryByText(paragraph.text)).toBeNull();
});

test('offers another delete attempt without hiding an unsaved deletion', async () => {
  stubApi(() => Response.json({}, { status: 503 }));
  const view = renderApp();
  await ask(view, 'Keep if deletion fails');
  await view.findByRole('alert');
  const dialog = await openDeleteChat(view);
  const confirm = within(dialog).getByRole('button', { name: 'Delete chat' });
  vi.spyOn(IDBObjectStore.prototype, 'delete').mockImplementationOnce(() => {
    throw new Error('Storage unavailable');
  });
  fireEvent.click(confirm);
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('Could not delete this chat.');
  expect(view.getByRole('heading', { name: 'Keep if deletion fails', level: 1 })).toBeInTheDocument();
  fireEvent.click(confirm);
  await waitFor(() => expect(view.queryByRole('button', { name: 'Keep if deletion fails' })).toBeNull());
});

test('keeps the editor during composition and only sends with an unmodified Enter', async () => {
  const stream = answerStream();
  const fetchDocument = stubApi(() => stream.response);
  const view = renderApp('/ask?mode=general');
  await view.findByRole('heading', { name: 'What can I help with?', level: 1 });
  const question = view.getByRole('textbox', { name: 'Question' });
  const send = view.getByRole('button', { name: 'Send' });
  expect(send).toBeDisabled();

  fireEvent.compositionStart(question);
  fireEvent.input(question, { target: { value: '東京' }, isComposing: true });
  expect(fireEvent.keyDown(question, { key: 'Enter', isComposing: true })).toBe(true);
  expect(question).toHaveValue('東京');
  expect(send).toBeDisabled();
  fireEvent.compositionEnd(question, { data: '東京' });
  await waitFor(() => expect(send).toBeEnabled());

  expect(fireEvent.keyDown(question, { key: 'Enter', shiftKey: true })).toBe(true);
  fireEvent.input(question, { target: { value: '東京\nA new line' } });
  expect(fetchDocument.mock.calls.every(([path]) => path !== '/api/chat')).toBe(true);
  expect(fireEvent.keyDown(question, { key: 'Enter' })).toBe(false);
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/chat', expect.objectContaining({
    body: JSON.stringify({ prompt: '東京\nA new line' }),
  })));
  expect(question).toHaveValue('');
  fireEvent.click(view.getByRole('button', { name: 'Stop' }));
  await view.findByText('Answer stopped.');
});

test('restores unsent text for separate conversations and draft modes after navigation', async () => {
  const history = await openHistory();
  await history.create({
    id: crypto.randomUUID(), title: 'Saved PDF one', mode: 'pdfs', updatedAt: 1, turns: [],
  });
  await history.create({
    id: crypto.randomUUID(), title: 'Saved PDF two', mode: 'pdfs', updatedAt: 2, turns: [],
  });
  history.close();
  stubApi(() => Response.json({}, { status: 404 }));
  const view = renderApp();
  const field = () => view.getByRole('textbox', { name: 'Question' });
  const type = (value: string) => fireEvent.input(field(), { target: { value } });
  const expectText = (value: string) => waitFor(() => expect(field()).toHaveValue(value));

  await view.findByRole('heading', { name: 'Saved PDF two', level: 1 });
  type('Draft for PDF two');
  fireEvent.click(view.getByRole('button', { name: 'Saved PDF one' }));
  await expectText('');
  type('Draft for PDF one');
  fireEvent.click(view.getByRole('button', { name: 'Saved PDF two' }));
  await expectText('Draft for PDF two');

  fireEvent.click(view.getByRole('button', { name: 'New chat' }));
  await expectText('');
  type('Draft for a new PDF chat');
  fireEvent.click(view.getByRole('link', { name: 'General chat' }), { button: 0 });
  await expectText('');
  type('Draft for a new General chat');
  fireEvent.click(view.getByRole('link', { name: 'Documents' }), { button: 0 });
  await view.findByRole('heading', { name: 'Documents', level: 1 });
  fireEvent.click(view.getByRole('link', { name: 'General chat' }), { button: 0 });
  await expectText('Draft for a new General chat');
  fireEvent.change(view.getByRole('combobox', { name: 'Chat mode' }), { target: { value: 'pdfs' } });
  await expectText('Draft for a new PDF chat');
  fireEvent.click(view.getByRole('button', { name: 'Saved PDF one' }));
  await expectText('Draft for PDF one');
});

test('streams General chat in an empty library and restores its mode', async () => {
  const first = answerStream();
  const followUp = answerStream();
  const attempts = [first.response, followUp.response];
  const writeText = vi.fn<Navigator['clipboard']['writeText']>().mockResolvedValue(undefined);
  vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText } }));
  const fetchDocument = stubApi(() => attempts.shift() ?? Response.error(), () => Response.json({ status: 'empty' }));
  const view = renderApp();
  await view.findByRole('button', { name: 'Upload a PDF' });
  fireEvent.change(view.getByRole('combobox', { name: 'Chat mode' }), { target: { value: 'general' } });
  await view.findByRole('heading', { name: 'What can I help with?', level: 1 });
  fireEvent.input(view.getByRole('textbox', { name: 'Question' }), { target: { value: 'General question' } });
  const send = await view.findByRole('button', { name: 'Send' });
  await waitFor(() => expect(send).toBeEnabled());
  expect(view.queryByRole('button', { name: /^PDF scope, / })).toBeNull();
  fireEvent.click(send);
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/chat', expect.objectContaining({
    body: JSON.stringify({ prompt: 'General question' }),
  })));
  await first.write({ type: 'delta', text: 'You chose Sofia.' });
  await first.write({ type: 'done' });
  await view.findByText('Answer complete.');

  fireEvent.input(view.getByRole('textbox', { name: 'Question' }), { target: { value: 'Where did I pick?' } });
  await waitFor(() => expect(view.getByRole('button', { name: 'Send' })).toBeEnabled());
  fireEvent.click(view.getByRole('button', { name: 'Send' }));
  await waitFor(() => expect(fetchDocument).toHaveBeenCalledWith('/api/chat', expect.objectContaining({
    body: JSON.stringify({
      prompt: 'Where did I pick?',
      history: [
        { role: 'user', content: 'General question' },
        { role: 'assistant', content: 'You chose Sofia.' },
      ],
    }),
  })));
  const introduction = '### Example\n\n1. Use **Python**.\n\n``';
  const code = '`python\nif node:\n    return node';
  const conclusion = '\n```\n\n| Language | Check |\n| --- | --- |\n| Python | Use `node` |\n\n' +
    'Use `node`. [Example link](https://example.test)\n\n' +
    '<b>raw HTML</b> [Blocked link](javascript:alert(1)) ![Image description](https://example.test/image.png)';
  await followUp.write({ type: 'delta', text: introduction });
  const followUpTurn = within(view.getByRole('article', { name: 'Where did I pick?' }));
  expect(await followUpTurn.findByRole('heading', { name: 'Example', level: 3 })).toBeInTheDocument();
  expect(followUpTurn.getByRole('listitem').querySelector('strong')).toHaveTextContent('Python');
  await followUp.write({ type: 'delta', text: code });
  const answer = followUpTurn.getByRole('region', { name: 'Answer' });
  await waitFor(() => expect(answer.querySelector('pre code')?.textContent).toBe('if node:\n    return node'));
  const copyCode = within(answer).getByRole('button', { name: 'Copy code' });
  copyCode.focus();
  fireEvent.click(copyCode);
  await within(answer).findByText('Code copied.');
  expect(writeText).toHaveBeenCalledWith('if node:\n    return node');
  await followUp.write({ type: 'delta', text: conclusion });
  expect(await within(answer).findByRole('link', { name: 'Example link' })).toHaveAttribute('href', 'https://example.test');
  expect(within(answer).getByRole('button', { name: 'Copy code' })).toHaveFocus();
  expect(within(answer).getByRole('table')).toHaveTextContent('Python');
  expect(answer.querySelector('p code')).toHaveTextContent('node');
  expect(answer).toHaveTextContent('<b>raw HTML</b>');
  expect(answer).toHaveTextContent('Image description');
  expect(answer.querySelector('b, img')).toBeNull();
  expect(within(answer).queryByRole('link', { name: 'Blocked link' })).toBeNull();
  fireEvent.click(within(answer).getByRole('button', { name: 'Copy answer Markdown' }));
  await within(answer).findByText('Answer Markdown copied.');
  expect(writeText).toHaveBeenCalledWith(introduction + code + conclusion);
  fireEvent.click(view.getByRole('button', { name: 'Stop' }));
  expect(await view.findByText('Answer stopped.')).toBeInTheDocument();
  expect(answer.querySelector('pre code')?.textContent).toBe('if node:\n    return node\n');
  expect(fetchDocument.mock.calls.filter(([path]) => path === '/api/chat')[1]?.[1].signal?.aborted).toBe(true);

  view.unmount();
  const restored = renderApp();
  const restoredTurn = within(await restored.findByRole('article', { name: 'Where did I pick?' }));
  expect(restoredTurn.getByRole('region', { name: 'Answer' }).querySelector('pre code')?.textContent)
    .toBe('if node:\n    return node\n');
  expect(restored.getByRole('button', { name: 'Send' })).toBeDisabled();
  expect(fetchDocument.mock.calls.every(([path]) => path !== '/api/documents/ask')).toBe(true);
});

test('opens the original page route directly on each load and reports an unavailable image', async () => {
  stubPageText();
  const view = renderApp(sourcePath);
  expect(await view.findByRole('heading', { name: 'Page 2' })).toBeInTheDocument();
  const image = await view.findByRole('img', { name: 'Original PDF page 2' });
  expect(image).toHaveAttribute('src', 'blob:plain-preview');
  fireEvent.load(image);
  expect(view.queryByRole('alert')).toBeNull();

  view.unmount();
  const reloaded = renderApp(sourcePath);
  expect(await reloaded.findByRole('heading', { name: 'Page 2' })).toBeInTheDocument();
  fireEvent.error(await reloaded.findByRole('img', { name: 'Original PDF page 2' }));
  expect(await reloaded.findByRole('alert')).toHaveTextContent('Page preview unavailable.');
  expect(reloaded.getByRole('heading', { name: 'Page 2' })).toBeInTheDocument();
});

test('shows the PDF before its exact saved passage on opening and reloading its link', async () => {
  const previewPath = `/api${sourcePath}/preview?start=7&end=22`;
  const fetchDocument = stubApi((path) => {
    if (path === pageTextPath) return Response.json({ page_number: 2, text: sourceText });
    if (path === previewPath) return new Response('plain raster', {
      headers: { 'Content-Type': 'image/png', 'X-PDF-Highlight': 'unavailable' },
    });
    return Response.json({}, { status: 404 });
  });
  const createObjectURL = vi.fn(() => 'blob:plain-preview');
  const revokeObjectURL = vi.fn();
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }));
  const path = `${sourcePath}?start=0000000000000007&end=0000000000000022`;
  const { artifact } = await captureArtifact(async () => {
    for (let i = 0; i < 2; i++) {
      const view = renderApp(path);
      const image = await view.findByRole('img', { name: 'Original PDF page 2' });
      expect(image).toHaveAttribute('src', 'blob:plain-preview');
      fireEvent.load(image);
      const mark = await view.findByText('<b>evidence</b>', { selector: 'mark', exact: true });
      expect(mark.parentElement?.textContent).toBe(sourceText);
      expect(view.container.querySelector('b')).toBeNull();
      expect(image.compareDocumentPosition(mark)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
      expect(image).toHaveAccessibleDescription('<b>evidence</b>');
      expect(await view.findByText('Highlight unavailable.')).toHaveAttribute('role', 'status');
      view.unmount();
    }
  }, { scenario: 'highlighted-page-text' });
  expect(fetchDocument.mock.calls.filter(([path]) => path === pageTextPath)).toHaveLength(2);
  expect(fetchDocument.mock.calls.filter(([path]) => path === previewPath)).toHaveLength(2);
  expect(revokeObjectURL).toHaveBeenCalledTimes(2);
  expectNoDiagnostics(artifact, { allow: ['FALLBACK_FLASH'] });
});

test.each(['', '?start=7', '?start=7&end=99', '?start=7&end=7', '?start=-1&end=22',
  '?start=7.0&end=22', '?start=7&start=4&end=22'])('leaves page text readable with an absent or invalid range (%s)', async (query) => {
  stubPageText();
  const view = renderApp(`${sourcePath}${query}`);
  fireEvent.load(await view.findByRole('img', { name: 'Original PDF page 2' }));
  const content = await view.findByText(/^😀 head/, { selector: 'pre' });
  expect(content.textContent).toBe(sourceText);
  expect(view.container.querySelector('mark')).toBeNull();
});

test.each([
  '?start=00000000000000007&end=22',
  '?start=7&end=00000000000000022',
  '?start=٧&end=22',
  '?start=7&end=9007199254740992',
])('opens a plain preview for an invalid offset (%s)', async (query) => {
  const fetchDocument = stubPageText();
  const view = renderApp(`${sourcePath}${query}`);
  const image = await view.findByRole('img', { name: 'Original PDF page 2' });
  expect(image).toHaveAttribute('src', 'blob:plain-preview');
  fireEvent.load(image);
  expect(await view.findByText(/^😀 head/, { selector: 'pre' })).toHaveTextContent('<b>evidence</b>');
  expect(view.container.querySelector('mark')).toBeNull();
  expect(fetchDocument.mock.calls.map(([path]) => path)).toEqual([`/api${sourcePath}/preview`, pageTextPath]);
});

test('reads PDF pages and extracted text in independent panes and returns to document details', async () => {
  const mockApi = stubApi((path) => {
    if (path === `/api/documents/${documentId}/extraction`) {
      return Response.json({
        filename: 'Library hours.pdf',
        pages: [
          { page_number: 1, text: 'Weekday hours' },
          { page_number: 2, text: 'Weekend hours' },
          { page_number: 3, text: '' },
        ],
      });
    }
    return new Response('page raster', { headers: { 'Content-Type': 'image/png' } });
  });
  vi.stubGlobal('URL', Object.assign(class extends URL {}, {
    createObjectURL: () => 'blob:reader-preview',
    revokeObjectURL: vi.fn(),
  }));
  const view = renderApp(`/documents/${documentId}`);

  expect(await view.findByRole('heading', { name: 'Library hours.pdf' })).toBeVisible();
  const pdf = within(view.getByRole('region', { name: 'PDF pages' }));
  const text = within(view.getByRole('region', { name: 'Extracted text' }));
  expect(text.getByText('Weekday hours')).toBeVisible();
  expect(text.getByText('Weekend hours')).toBeVisible();
  expect(text.getByText('No text was extracted from this page.')).toBeVisible();
  expect(await pdf.findByRole('img', { name: 'Original PDF page 1' })).toBeVisible();
  expect(pdf.queryByRole('img', { name: 'Original PDF page 3' })).toBeNull();

  const pdfPicker = view.getByRole('combobox', { name: 'Jump to PDF page' });
  const textPicker = view.getByRole('combobox', { name: 'Jump to extracted text page' });
  fireEvent.change(pdfPicker, { target: { value: '3' } });
  expect(pdf.getByRole('region', { name: 'Page 3' })).toHaveFocus();
  expect(textPicker).toHaveValue('1');
  expect(await pdf.findByRole('img', { name: 'Original PDF page 3' })).toBeVisible();
  fireEvent.change(textPicker, { target: { value: '2' } });
  expect(text.getByRole('region', { name: 'Page 2' })).toHaveFocus();
  expect(pdfPicker).toHaveValue('3');
  expect(view.getByRole('link', { name: 'Back to Documents' })).toHaveAttribute('href', `/?document=${documentId}`);
  expect(mockApi.mock.calls.map(([path]) => path)).toEqual([
    `/api/documents/${documentId}/extraction`,
    `/api/documents/${documentId}/pages/1/preview`,
    `/api/documents/${documentId}/pages/3/preview`,
  ]);
});

test.each([true, false])('reports a failed ranged preview when text availability is %s', async (textAvailable) => {
  stubApi((path) => path === pageTextPath && textAvailable
    ? Response.json({ page_number: 2, text: sourceText })
    : Response.json({}, { status: 503 }));
  const view = renderApp(`${sourcePath}?start=7&end=22`);
  expect(await view.findByRole('button', { name: 'Retry preview' })).toBeInTheDocument();
  if (textAvailable) {
    expect(await view.findByText('<b>evidence</b>', { selector: 'mark', exact: true })).toBeInTheDocument();
  } else {
    expect(await view.findByText('Page text unavailable.')).toHaveAttribute('role', 'status');
  }
});

test('retries the same highlighted preview and keeps the route back to the answer', async () => {
  const previewPath = `/api${sourcePath}/preview?start=7&end=22`;
  let attempts = 0;
  stubApi((path) => {
    if (path === pageTextPath) return Response.json({ page_number: 2, text: sourceText });
    if (path === previewPath && ++attempts === 2) {
      return new Response('marked page', {
        headers: { 'Content-Type': 'image/png', 'X-PDF-Highlight': 'applied' },
      });
    }
    return Response.json({}, { status: 503 });
  });
  vi.stubGlobal('URL', Object.assign(class extends URL {}, {
    createObjectURL: () => 'blob:marked-preview',
    revokeObjectURL: vi.fn(),
  }));
  const context = new URLSearchParams({ chat: documentId, citation: 'citation-turn-1' });
  const view = renderApp(`${sourcePath}?start=7&end=22#${context}`);
  const retry = await view.findByRole('button', { name: 'Retry preview' });
  expect(view.getByRole('alert')).toHaveTextContent('Page preview unavailable.');
  retry.focus();
  fireEvent.click(retry);
  const image = await view.findByRole('img', { name: 'Original PDF page 2' });
  expect(image).toHaveAttribute('src', 'blob:marked-preview');
  await waitFor(() => expect(image).toHaveAccessibleDescription('<b>evidence</b>'));
  expect(view.getByRole('heading', { name: 'Page 2' })).toHaveFocus();
  expect(view.getByRole('link', { name: 'Back to conversation' })).toHaveAttribute('href', `/ask?chat=${documentId}#citation-turn-1`);
  expect(view.getByRole('link', { name: 'Open full PDF' })).toHaveAttribute('href', `/documents/${documentId}?page=2#${context}`);
});

test('reports a deleted source as unavailable', async () => {
  stubApi(() => Response.json({ detail: 'Document not found.' }, { status: 404 }));
  const view = renderApp(`${sourcePath}?start=7&end=22`);
  expect(await view.findByRole('alert')).toHaveTextContent('Source unavailable.');
  expect(view.container.querySelector('mark')).toBeNull();
});

test('shows an initial request failure and then a distinct insufficient-evidence result', async () => {
  const stream = answerStream();
  stubApi((_path, init) => init.body === JSON.stringify({ question: 'Service unavailable' })
    ? Response.json({ detail: 'Internal service details' }, { status: 503 })
    : stream.response);
  const view = renderApp();
  await ask(view, 'Service unavailable');
  expect(await view.findByRole('alert')).toHaveTextContent('Could not start an answer.');
  expect(view.queryByText('Internal service details')).toBeNull();

  await ask(view, 'Unanswerable question');
  await stream.write({ type: 'done', outcome: 'insufficient_evidence' });
  expect(await view.findByText('The indexed documents don’t provide enough evidence to answer.'))
    .toBeInTheDocument();
  expect(within(view.getByRole('article', { name: 'Unanswerable question' })).queryByRole('alert')).toBeNull();
  expect(view.queryByRole('region', { name: 'Answer' })).toBeNull();
});

test.each([
  { type: 'error', code: 'generation_failed', message: 'Internal service details' },
  null,
])('retains cited paragraphs when a stream is interrupted (%j)', async (terminal) => {
  const stream = answerStream();
  stubApi(() => stream.response);
  const view = renderApp();
  await ask(view, 'Interrupted question');
  await stream.write(paragraph);
  expect(await view.findByText(paragraph.text)).toBeInTheDocument();

  if (terminal === null) await stream.close();
  else await stream.write(terminal);
  expect(await view.findByRole('alert')).toHaveTextContent('Answer incomplete.');
  expect(view.getByText(paragraph.text)).toBeInTheDocument();
  expect(view.queryByText('Internal service details')).toBeNull();
});

test.each([
  { ...citation, document_id: 'https://example.test' },
  { ...citation, document_id: `${documentId}/../other` },
  { ...citation, page_number: 0 },
  { ...citation, page_number: '2/../1' },
  { ...citation, start_offset: -1 },
  { ...citation, end_offset: '40&start=1' },
])('rejects a whole paragraph with invalid citation coordinates (%j)', async (forged) => {
  const stream = answerStream();
  stubApi(() => stream.response);
  const view = renderApp();
  await ask(view, 'Does this cite an original page?');
  await stream.write({
    ...paragraph,
    citations: [citation, { ...forged, href: 'https://example.test' }],
  });

  expect(await view.findByRole('alert')).toHaveTextContent('Answer incomplete.');
  expect(view.queryByRole('region', { name: 'Answer' })).toBeNull();
  expect(view.queryByText(paragraph.text)).toBeNull();
});
