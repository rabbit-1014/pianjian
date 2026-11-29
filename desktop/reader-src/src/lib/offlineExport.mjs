const escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')
export function offlineMindmapHtml(root, title, script, styles) {
  const data = JSON.stringify(root).replaceAll('<', '\\u003c').replaceAll('&', '\\u0026')
  const safeScript = script.replace(/<\/script/gi, '<\\/script')
  return `<!doctype html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escapeHtml(title || 'BiliNote思维导图')}</title><style>${styles}</style><style>body{margin:0;padding:0;font-family:sans-serif}#mindmap{display:block;width:100%;height:100vh}</style></head><body><svg id="mindmap"></svg><script>${safeScript}</script><script>VaaMindmap.renderMindmap(${data});</script></body></html>`
}
