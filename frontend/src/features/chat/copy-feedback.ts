import { createSignal } from 'solid-js';

export function useCopyFeedback(label: string) {
  const [feedback, setFeedback] = createSignal('');

  async function copy(text: string) {
    setFeedback('');
    try {
      await navigator.clipboard.writeText(text);
      setFeedback(`${label} copied.`);
    } catch {
      setFeedback(`Could not copy ${label.toLowerCase()}.`);
    }
  }

  return { feedback, copy };
}
