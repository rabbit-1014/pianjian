import {test} from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {transformer} from '../src/lib/markmapCore.mjs'
import {offlineMindmapHtml} from '../src/lib/offlineExport.mjs'
import {Script} from 'node:vm'
test('preview and HTML export do not use remote script loaders', () => {
  const preview = fs.readFileSync(new URL('../src/lib/markmap.ts', import.meta.url), 'utf8')
  const component = fs.readFileSync(new URL('../src/pages/HomePage/components/MarkmapComponent.tsx', import.meta.url), 'utf8')
  assert.doesNotMatch(preview, /\bload(?:CSS|JS)\s*\(/)
  assert.doesNotMatch(component, /<script\s+src=["']https?:/)
})
test('offline transformer retains formatted math and highlighted code with no downloadable assets', () => {
  const result = transformer.transform('# Formula $x^2$\n\n```js\nconst value = 1;\n```')
  const content = JSON.stringify(result.root)
  assert.match(content, /katex/)
  assert.match(content, /hljs/)
  assert.deepEqual(transformer.getAssets(), {styles: [], scripts: []})
})
test('standalone HTML embeds its runtime and does not turn title or source into scripts', () => {
  const html = offlineMindmapHtml({content:'</script><script>bad()</script>'}, '<script>title</script>', 'var VaaMindmap={renderMindmap(){}};', '.katex{}')
  assert.doesNotMatch(html, /<script[^>]+src=/)
  assert.match(html, /&lt;script&gt;title/)
  assert.match(html, /\\u003c\/script>/)
  assert.equal((html.match(/<script>/g) || []).length, 2)
})
test('generated standalone export has inline runtime, fonts and valid script syntax', async () => {
  const {offlineScript, offlineStyles} = await import('../src/generated/offlineRuntime.ts')
  const root = transformer.transform('# Saved formula $x^2$\n\n```js\nconst value = 1;\n```').root
  const html = offlineMindmapHtml(root, 'Saved content', offlineScript, offlineStyles)
  assert.doesNotMatch(html, /<(?:script|link)\b[^>]*(?:src|href)=["']https?:/i)
  assert.doesNotMatch(offlineStyles, /url\((?!data:)/i)
  assert.match(offlineStyles, /data:font\/woff2;base64/)
  assert.match(offlineScript, /renderMindmap/)
  for (const [,script] of html.matchAll(/<script>([\s\S]*?)<\/script>/g)) assert.doesNotThrow(() => new Script(script))
})
