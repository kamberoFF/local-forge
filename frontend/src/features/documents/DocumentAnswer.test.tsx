import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { cleanup, fireEvent, render, waitFor, within } from '@solidjs/testing-library';
import { IDBFactory, IDBObjectStore } from 'fake-indexeddb';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import App from '../../App';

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
  const submit = view.getByRole('button', { name: 'Ask PDFs' });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
}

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
  const submit = await view.findByRole('button', { name: 'Ask PDFs' });
  expect(await view.findByRole('link', { name: 'Upload a PDF' })).toHaveAttribute('href', '/#upload-heading');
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
  expect(await view.findByRole('button', { name: 'Ask PDFs' })).toBeDisabled();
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
  const dialog = view.container.querySelector('dialog[aria-labelledby="delete-chat-heading"]');
  if (dialog instanceof HTMLDialogElement && typeof dialog.showModal !== 'function') {
    Object.defineProperties(dialog, {
      showModal: { value: () => { dialog.open = true; } },
      close: { value: () => { dialog.open = false; } },
    });
  }
  fireEvent.click(view.getByRole('button', { name: 'Delete' }));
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
  await waitFor(() => expect(view.queryByRole('button', { name: /Delete this chat/ })).toBeNull());
  expect(fetchDocument.mock.calls.find(([path]) => path === '/api/documents/ask')?.[1].signal?.aborted).toBe(true);
  view.unmount();

  const restored = renderApp();
  await waitFor(() => expect(restored.getByRole('button', { name: 'New chat' })).toBeEnabled());
  expect(restored.queryByRole('button', { name: /Delete this chat/ })).toBeNull();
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

test('streams General chat in an empty library and restores its mode', async () => {
  const first = answerStream();
  const followUp = answerStream();
  const attempts = [first.response, followUp.response];
  const fetchDocument = stubApi(() => attempts.shift() ?? Response.error(), () => Response.json({ status: 'empty' }));
  const view = renderApp();
  await view.findByRole('link', { name: 'Upload a PDF' });
  fireEvent.change(view.getByRole('combobox', { name: 'Chat mode' }), { target: { value: 'general' } });
  fireEvent.input(view.getByRole('textbox', { name: 'Question' }), { target: { value: 'General question' } });
  const send = await view.findByRole('button', { name: 'Send' });
  await waitFor(() => expect(send).toBeEnabled());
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
  await followUp.write({ type: 'delta', text: 'One' });
  expect(await view.findByText('One')).toBeInTheDocument();
  await followUp.write({ type: 'delta', text: ' two.' });
  expect(await view.findByText('One two.')).toBeInTheDocument();
  fireEvent.click(view.getByRole('button', { name: 'Stop' }));
  expect(await view.findByText('Answer stopped.')).toBeInTheDocument();
  expect(view.getByText('One two.')).toBeInTheDocument();
  expect(fetchDocument.mock.calls.filter(([path]) => path === '/api/chat')[1]?.[1].signal?.aborted).toBe(true);

  view.unmount();
  const restored = renderApp();
  expect(await restored.findByText('One two.')).toBeInTheDocument();
  expect(restored.getByRole('button', { name: 'Send' })).toBeEnabled();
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
  const view = renderApp(`${sourcePath}?start=7&end=22`);
  const retry = await view.findByRole('button', { name: 'Retry preview' });
  expect(view.getByRole('alert')).toHaveTextContent('Page preview unavailable.');
  retry.focus();
  fireEvent.click(retry);
  const image = await view.findByRole('img', { name: 'Original PDF page 2' });
  expect(image).toHaveAttribute('src', 'blob:marked-preview');
  await waitFor(() => expect(image).toHaveAccessibleDescription('<b>evidence</b>'));
  expect(view.getByRole('heading', { name: 'Page 2' })).toHaveFocus();
  expect(view.getByRole('link', { name: 'Back to conversation' })).toHaveAttribute('href', '/ask#conversation-transcript');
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
