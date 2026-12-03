import { cleanup, fireEvent, render, waitFor, within } from '@solidjs/testing-library';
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

test('starts a new chat from either mode link and opens saved chats from history', async () => {
  const history = await openHistory();
  await history.create({ id: 'pdfs', mode: 'pdfs', title: 'Saved PDF chat', updatedAt: 1, turns: [] });
  await history.create({ id: 'general', mode: 'general', title: 'Saved General chat', updatedAt: 2, turns: [] });
  history.close();

  const view = renderWorkspace('/ask?mode=general');
  expect(await view.findByRole('heading', { name: 'What can I help with?' })).toBeVisible();
  expect(view.getByRole('link', { name: 'General chat' })).toHaveAttribute('aria-current', 'page');
  expect(view.queryByRole('button', { name: /^PDF scope/ })).toBeNull();

  fireEvent.click(view.getByRole('button', { name: 'Help me draft an email' }));
  const question = view.getByRole('textbox', { name: 'Question' });
  expect(question).toHaveValue('Help me draft an email');
  expect(question).toHaveFocus();
  expect(view.queryByRole('article')).toBeNull();

  fireEvent.click(view.getByRole('link', { name: 'Ask PDFs' }), { button: 0 });
  expect(await view.findByRole('heading', { name: 'What’s in your PDFs?' })).toBeVisible();
  expect(view.getByRole('button', { name: /^PDF scope/ })).toBeVisible();
  expect(view.getByRole('button', { name: 'Find key dates and deadlines' })).toBeVisible();

  window.history.back();
  expect(await view.findByRole('heading', { name: 'What can I help with?' })).toBeVisible();
  window.history.forward();
  expect(await view.findByRole('heading', { name: 'What’s in your PDFs?' })).toBeVisible();

  const sidebar = within(view.getByRole('navigation', { name: 'Chat history' }));
  fireEvent.click(sidebar.getByRole('button', { name: 'Saved PDF chat' }));
  expect(await view.findByRole('heading', { name: 'Saved PDF chat' })).toBeVisible();
  await waitFor(() => expect(window.location.search).toBe(''));
  fireEvent.click(view.getByRole('link', { name: 'Ask PDFs' }), { button: 0 });
  expect(await view.findByRole('heading', { name: 'What’s in your PDFs?' })).toBeVisible();

  fireEvent.click(sidebar.getByRole('button', { name: 'Saved General chat' }));
  expect(await view.findByRole('heading', { name: 'Saved General chat' })).toBeVisible();
  expect(view.getByRole('link', { name: 'General chat' })).toHaveAttribute('aria-current', 'page');
  fireEvent.click(view.getByRole('link', { name: 'General chat' }), { button: 0 });
  expect(await view.findByRole('heading', { name: 'What can I help with?' })).toBeVisible();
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

test('renames a sidebar chat without leaving the current conversation', async () => {
  const history = await openHistory();
  await history.create({ id: 'active', mode: 'general', title: 'Active conversation', updatedAt: 2, turns: [] });
  await history.create({ id: 'other', mode: 'general', title: 'Earlier conversation', updatedAt: 1, turns: [] });
  history.close();

  const view = renderWorkspace('/ask?mode=general');
  const sidebar = within(view.getByRole('navigation', { name: 'Chat history' }));
  fireEvent.click(await sidebar.findByRole('button', { name: 'Active conversation' }));
  expect(await view.findByRole('heading', { name: 'Active conversation' })).toBeVisible();
  const rename = Array.from(view.container.querySelectorAll('dialog')).find((dialog) =>
    dialog.querySelector('h2')?.textContent === 'Rename chat',
  );
  if (rename && typeof rename.showModal !== 'function') {
    Object.defineProperties(rename, {
      showModal: { value: () => { rename.open = true; } },
      close: { value: () => { rename.open = false; } },
    });
  }
  fireEvent.click(sidebar.getByRole('button', { name: 'Rename chat: Earlier conversation' }));
  const dialog = within(await view.findByRole('dialog', { name: 'Rename chat' }));
  expect(dialog.getByRole('textbox', { name: 'Chat title' })).toHaveValue('Earlier conversation');
  fireEvent.input(dialog.getByRole('textbox', { name: 'Chat title' }), { target: { value: 'Updated conversation' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save title' }));

  expect(await sidebar.findByRole('button', { name: 'Updated conversation' })).toBeVisible();
  expect(view.getByRole('heading', { name: 'Active conversation' })).toBeVisible();
});

test('highlights a selected chat only while the conversation is open', async () => {
  const history = await openHistory();
  await history.create({ id: 'active', mode: 'general', title: 'Active conversation', updatedAt: 1, turns: [] });
  history.close();

  const view = renderWorkspace('/ask');
  const row = await view.findByRole('button', { name: 'Active conversation' });
  expect(row).toHaveAttribute('aria-current', 'true');
  fireEvent.click(view.getByRole('link', { name: 'Documents' }), { button: 0 });
  expect(await view.findByRole('heading', { name: 'Documents' })).toBeVisible();
  expect(row).not.toHaveAttribute('aria-current');
  fireEvent.click(row);
  expect(await view.findByRole('heading', { name: 'Active conversation' })).toBeVisible();
  expect(row).toHaveAttribute('aria-current', 'true');
});

test('remembers a keyboard-resized sidebar across reloads', async () => {
  const view = renderWorkspace('/');
  const separator = view.getByRole('separator', { name: 'Resize sidebar' });
  fireEvent.keyDown(separator, { key: 'ArrowRight' });
  await waitFor(() => expect(separator).toHaveAttribute('aria-valuenow', '264'));
  view.unmount();

  const restored = renderWorkspace('/');
  await waitFor(() => expect(restored.getByRole('separator', { name: 'Resize sidebar' })).toHaveAttribute('aria-valuenow', '264'));
});
