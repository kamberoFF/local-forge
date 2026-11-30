import { Title } from '@solidjs/meta';
import type { RouteDefinition } from '@solidjs/router';
import { httpStatus } from '@solidjs/web';
import { paths } from '../router';

// The catch-all route. httpStatus() is a no-op in the browser and takes
// effect when SSR is enabled; it runs in preload so the status code is set
// before the response head flushes.
export const route = {
  preload: () => httpStatus(404),
} satisfies RouteDefinition;

export default function NotFound() {
  return (
    <main class="min-h-full bg-canvas px-4 py-12 text-ink sm:px-8">
      <Title>Page not found | Local Forge</Title>
      <h1 class="my-4 text-4xl font-bold">Page not found</h1>
      <p class="my-4">
        <a
          class="font-semibold text-accent underline decoration-2 underline-offset-4 hover:text-accent-hover"
          href={paths()}
        >
          Back to documents
        </a>
      </p>
    </main>
  );
}
