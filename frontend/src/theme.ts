const storageKey = 'local-forge-theme';

type Theme = 'system' | 'light' | 'dark';

export function parseTheme(value: string | null): Theme {
  return value === 'light' || value === 'dark' ? value : 'system';
}

export function readTheme(): Theme {
  try {
    return parseTheme(localStorage.getItem(storageKey));
  } catch {
    return 'system';
  }
}

export function saveTheme(theme: Theme) {
  try {
    localStorage.setItem(storageKey, theme);
  } catch {
    // Keep working when browser storage is unavailable.
  }
}

export const initializeTheme = `try {
  const theme = localStorage.getItem(${JSON.stringify(storageKey)});
  if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
} catch {}`;
