import type { ParentProps } from 'solid-js';
import { HydrationScript } from '@solidjs/web';
import { initializeTheme, themeFaviconId } from './theme';

// The document shell (the index.html replacement), picked up by the
// src/Document.* convention; it must render the full <html> and ships no
// client JS. <HydrationScript /> is stripped from the prerendered shell in
// client mode and activates under `ssr: true`. Delete this file to fall
// back to the plugin's built-in shell.
export default function Document(props: ParentProps) {
  return (
    <html lang="en" data-theme="system">
      <head>
        <meta charset="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1, interactive-widget=resizes-content" />
        <link id={themeFaviconId} rel="icon" type="image/svg+xml" href="/favicon.svg" />
        <title>Local Forge</title>
        <script>{initializeTheme}</script>
        <HydrationScript />
      </head>
      <body class="font-sans">{props.children}</body>
    </html>
  );
}
