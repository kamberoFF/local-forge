export class StreamInterrupted extends Error {}

export async function* readNdjson(
  response: Response,
  signal: AbortSignal,
): AsyncGenerator<unknown> {
  if (
    response.headers.get('Content-Type')?.split(';')[0]?.trim().toLowerCase() !==
      'application/x-ndjson' ||
    !response.body
  ) {
    throw new Error('The server did not return a stream.');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const cancel = () => void reader.cancel().catch(() => {});
  signal.addEventListener('abort', cancel, { once: true });
  let pending = '';
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read().catch(() => {
        throw new StreamInterrupted();
      });
      if (done) break;
      const lines = (pending + decoder.decode(value, { stream: true })).split('\n');
      pending = lines.pop() ?? '';
      for (const line of lines) {
        if (signal.aborted) return;
        const record: unknown = JSON.parse(line);
        yield record;
      }
    }
    throw new StreamInterrupted();
  } finally {
    signal.removeEventListener('abort', cancel);
    cancel();
    reader.releaseLock();
  }
}
