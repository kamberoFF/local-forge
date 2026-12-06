const storageKey = 'local-forge-theme';
const systemDarkQuery = '(prefers-color-scheme: dark)';
const faviconPaths = { light: '/favicon.svg', dark: '/favicon-dark.svg' };
export const themeFaviconId = 'theme-favicon';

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

export function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  const favicon = document.getElementById(themeFaviconId);
  if (!favicon) return;

  if (theme !== 'system') {
    favicon.setAttribute('href', faviconPaths[theme]);
    return;
  }

  const systemDark = window.matchMedia(systemDarkQuery);
  const updateFavicon = () => {
    favicon.setAttribute('href', systemDark.matches ? faviconPaths.dark : faviconPaths.light);
  };
  updateFavicon();
  systemDark.addEventListener('change', updateFavicon);
  return () => systemDark.removeEventListener('change', updateFavicon);
}

export const initializeTheme = `{
  let theme;
  try { theme = localStorage.getItem(${JSON.stringify(storageKey)}); } catch {}
  const explicit = theme === 'light' || theme === 'dark';
  if (explicit) document.documentElement.dataset.theme = theme;
  const dark = explicit ? theme === 'dark' : matchMedia(${JSON.stringify(systemDarkQuery)}).matches;
  document.getElementById(${JSON.stringify(themeFaviconId)})?.setAttribute(
    'href', dark ? ${JSON.stringify(faviconPaths.dark)} : ${JSON.stringify(faviconPaths.light)}
  );
}`;
