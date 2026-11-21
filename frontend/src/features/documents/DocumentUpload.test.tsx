import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';

import DocumentUpload from './DocumentUpload';

const id = '452f9921-9ca2-4faf-b803-ae31c8b81f18';
const document = { document_id: id, filename: 'sample.pdf', attempts: 0 };

afterEach(() => {
  window.history.replaceState(null, '', '/');
  vi.unstubAllGlobals();
});

test('uploads a PDF, follows its persisted status, and preserves the link', async () => {
  const fetchDocument = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({ ...document, status: 'pending' }, { status: 202 }),
    )
    .mockResolvedValueOnce(
      Response.json({ ...document, status: 'processing', attempts: 1 }),
    )
    .mockResolvedValueOnce(
      Response.json({
        ...document,
        status: 'completed',
        attempts: 1,
        page_count: 2,
      }),
    );
  vi.stubGlobal('fetch', fetchDocument);

  const { artifact } = await captureArtifact(
    async () => {
      const view = render(() => <DocumentUpload />);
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

      expect(await view.findByText('Processing')).toBeInTheDocument();
      expect(
        await view.findByText('2 pages extracted', {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      expect(new URL(window.location.href).searchParams.get('document')).toBe(
        id,
      );
      expect(fetchDocument).toHaveBeenCalledTimes(3);
    },
    { scenario: 'document-upload' },
  );

  expectNoDiagnostics(artifact);
});

test('opens a saved status URL and displays an extraction failure', async () => {
  window.history.replaceState(null, '', `/?document=${id}`);
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      Response.json({
        ...document,
        status: 'failed',
        attempts: 1,
        error_code: 'password_required',
      }),
    ),
  );

  const view = render(() => <DocumentUpload />);
  expect(
    await view.findByText('The PDF requires a password.'),
  ).toBeInTheDocument();
});
