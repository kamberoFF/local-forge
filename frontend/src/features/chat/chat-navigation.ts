import { paths } from '../../router';
import type { ChatMode } from './history';

export function askModeHref(mode: ChatMode): string {
  return `${paths.ask()}?${new URLSearchParams({ mode })}`;
}

export function modeFromSearch(search: string): ChatMode | undefined {
  const mode = new URLSearchParams(search).get('mode');
  if (mode === 'pdfs' || mode === 'general') return mode;
}
