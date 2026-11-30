import { cleanup, fireEvent, render, waitFor } from '@solidjs/testing-library';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import App from '../../App';
import { openHistory } from './history';

function renderWorkspace(path: string) {
  window.history.replaceState(null, '', path);
  return render(() => <App />);
}

beforeEach(() => {
  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ items: [], next_cursor: null })));
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.removeAttribute('data-theme');
  window.history.replaceState(null, '', '/');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('opens each chat mode from its link and keeps both modes of saved history accessible', async () => {
  const history = await openHistory();
  await history.create({ id: 'general', mode: 'general', title: 'Saved General chat', updatedAt: 1, turns: [] });
  await history.create({ id: 'pdfs', mode: 'pdfs', title: 'Saved PDF chat', updatedAt: 2, turns: [] });
  history.close();

  const view = renderWorkspace('/ask?mode=general');
  expect(await view.findByRole('heading', { name: 'Saved General chat' })).toBeVisible();
  expect(view.getByRole('link', { name: 'General chat' })).toHaveAttribute('aria-current', 'page');
  expect(view.queryByRole('button', { name: /^PDF scope/ })).toBeNull();

  fireEvent.click(view.getByRole('link', { name: 'Ask PDFs' }), { button: 0 });
  expect(await view.findByRole('heading', { name: 'Saved PDF chat' })).toBeVisible();
  expect(view.getByRole('button', { name: /^PDF scope/ })).toBeVisible();

  window.history.back();
  expect(await view.findByRole('heading', { name: 'Saved General chat' })).toBeVisible();
  window.history.forward();
  expect(await view.findByRole('heading', { name: 'Saved PDF chat' })).toBeVisible();

  fireEvent.click(view.getByRole('button', { name: 'Saved General chat' }));
  expect(await view.findByRole('heading', { name: 'Saved General chat' })).toBeVisible();
  await waitFor(() => expect(new URLSearchParams(window.location.search).get('mode')).toBe('general'));
  expect(view.getByRole('link', { name: 'General chat' })).toHaveAttribute('aria-current', 'page');
  expect(view.getByRole('link', { name: 'Ask PDFs' })).not.toHaveAttribute('aria-current');
});

test('the wordmark returns to the document library without a selected document', async () => {
  const view = renderWorkspace('/?document=452f9921-9ca2-4faf-b803-ae31c8b81f18');
  fireEvent.click(view.getByRole('link', { name: 'Local Forge home' }), { button: 0 });
  await waitFor(() => expect(window.location.search).toBe(''));
  expect(await view.findByRole('heading', { name: 'Documents' })).toBeVisible();
});

test('defaults to System and restores the selected appearance across remounts', async () => {
  const view = renderWorkspace('/ask');
  const selector = view.getByRole('combobox', { name: 'Theme' });
  expect(selector).toHaveValue('system');
  fireEvent.change(selector, { target: { value: 'dark' } });
  await waitFor(() => expect(document.documentElement).toHaveAttribute('data-theme', 'dark'));
  view.unmount();
  document.documentElement.removeAttribute('data-theme');

  const restored = renderWorkspace('/');
  const restoredSelector = restored.getByRole('combobox', { name: 'Theme' });
  expect(restoredSelector).toHaveValue('dark');
  await waitFor(() => expect(document.documentElement).toHaveAttribute('data-theme', 'dark'));
  fireEvent.change(restoredSelector, { target: { value: 'system' } });
  await waitFor(() => expect(document.documentElement).toHaveAttribute('data-theme', 'system'));
});
