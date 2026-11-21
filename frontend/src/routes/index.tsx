import { Title } from '@solidjs/meta';
import DocumentUpload from '../features/documents/DocumentUpload';

export default function Home() {
  return (
    <main class="min-h-screen bg-slate-50 px-4 py-10 text-slate-900 sm:py-16">
      <Title>Documents | Local Forge</Title>
      <div class="mx-auto max-w-2xl">
        <h1 class="text-4xl font-bold tracking-tight">Documents</h1>
        <p class="mt-3 text-slate-600">
          Upload a PDF to extract its text and page references.
        </p>
        <DocumentUpload />
      </div>
    </main>
  );
}
