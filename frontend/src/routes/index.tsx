import { Title } from '@solidjs/meta';
import DocumentUpload from '../features/documents/DocumentUpload';

export default function Home() {
  return (
    <main class="min-h-full bg-canvas px-3 py-5 text-ink sm:px-6 sm:py-7 lg:px-8 lg:py-8">
      <Title>Documents | Local Forge</Title>
      <DocumentUpload />
    </main>
  );
}
