// Test helper: compile a JSX/ESM source file to CommonJS (automatic JSX runtime),
// leaving every import external so tests can supply `require` fixtures.
// Uses rolldown (bundled with Vite 8); replaces the old esbuild `transform` calls.
import { rolldown } from 'rolldown'
import { fileURLToPath } from 'node:url'

export async function compileToCjs(urlOrPath) {
  const input = urlOrPath instanceof URL ? fileURLToPath(urlOrPath) : urlOrPath
  const bundle = await rolldown({ input, external: () => true, treeshake: false, logLevel: 'silent' })
  try {
    const { output } = await bundle.generate({ format: 'cjs', exports: 'named' })
    return output[0].code
  } finally {
    await bundle.close()
  }
}
