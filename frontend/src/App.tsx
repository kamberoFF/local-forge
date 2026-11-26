import { Loading } from 'solid-js';
import UploadStatus from './features/documents/UploadStatus';
import { UploadProvider } from './features/documents/upload-context';
import { paths, Router } from './router';
import './App.css';

export default function App() {
  return (
    <UploadProvider>
      <Router>
        {(props) => (
          <>
            <nav class="bg-slate-800 p-4">
              <a
                class="mx-0.5 inline-block rounded-lg px-3 py-1.5 font-semibold text-sky-300 no-underline transition-colors hover:bg-white/10 hover:text-sky-100 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-sky-600"
                href={paths()}
              >
                Documents
              </a>
              <a
                class="mx-0.5 inline-block rounded-lg px-3 py-1.5 font-semibold text-sky-300 no-underline transition-colors hover:bg-white/10 hover:text-sky-100 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-sky-600"
                href={paths.ask()}
              >
                Ask PDFs
              </a>
            </nav>
            <UploadStatus />
            <Loading fallback={<main class="px-4 py-12">Loading…</main>}>
              {props.children}
            </Loading>
          </>
        )}
      </Router>
    </UploadProvider>
  );
}
