# Local Forge frontend

See the [local development guide](../README.md) for Bun setup, startup, and verification commands.

Vite uses the SolidJS 2.0 plugin with diagnostics and filesystem routing. The production build writes the static site to `dist/client`. Run `bun run serve` after building to preview it locally.

Tailwind CSS utilities come from the `@tailwindcss/vite` plugin and the import in `src/App.css`. Sass compiles the shared stylesheet imported from `src/styles/main.scss`. Both stylesheets are loaded from `src/App.tsx`.
