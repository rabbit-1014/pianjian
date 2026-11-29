const MAX_PREVIEW_BYTES = 2 * 1024 * 1024

// Only the existing owner-bound endpoint is eligible, never a model-supplied raw path.
export function artifactDownloadPath(jobId, artifact) {
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(jobId) || !/^[0-9a-f]{64}$/.test(artifact.file_id)) return null
  const expected = '/api/bridge/artifacts/' + jobId + '/' + artifact.file_id
  return artifact.download_url === expected ? expected : null
}

export async function readArtifactMarkdown(job, fetchArtifact = globalThis.fetch, crypto = globalThis.crypto) {
  const native = {markdown: job.result.markdown, notice: '', artifactBacked: false}
  const markdownFiles = (Array.isArray(job.artifacts) ? job.artifacts : []).filter(file => /\.md$/i.test(file.name) || /^text\/markdown(?:;|$)/i.test(file.media_type))
  if (!markdownFiles.length) return native
  const fallback = reason => ({...native, notice: `${reason}下方显示处理回复，完整内容请查看文件区。`})
  if (markdownFiles.length !== 1) return fallback('有多份 Markdown 文件，暂未选择正文。')
  const file = markdownFiles[0]
  const path = artifactDownloadPath(job.job_id, file)
  if (!path || !Number.isSafeInteger(file.size) || file.size < 0 || !/^[0-9a-f]{64}$/.test(file.sha256)) return fallback('正文文件信息未通过核验，暂时无法预览。')
  if (file.size > MAX_PREVIEW_BYTES) return fallback('正文文件超过 2 MiB，暂时无法在此预览，可下载阅读。')
  try {
    const response = await fetchArtifact(path, {credentials: 'same-origin', cache: 'no-store', redirect: 'error'})
    if (!response.ok || response.redirected || !response.body) throw new Error('artifact_read_failed')
    const reader = response.body.getReader()
    const chunks = []
    let length = 0
    try {
      while (true) {
        const {done, value} = await reader.read()
        if (done) break
        length += value.byteLength
        if (length > file.size || length > MAX_PREVIEW_BYTES) throw new Error('artifact_size_mismatch')
        chunks.push(value)
      }
    } catch (error) {
      await reader.cancel().catch(() => {})
      throw error
    } finally { reader.releaseLock() }
    if (length !== file.size) throw new Error('artifact_size_mismatch')
    const bytes = new Uint8Array(length)
    let offset = 0
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength }
    const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), byte => byte.toString(16).padStart(2, '0')).join('')
    if (digest !== file.sha256) throw new Error('artifact_hash_mismatch')
    const markdown = new TextDecoder('utf-8', {fatal: true}).decode(bytes)
    return {markdown, notice: '', artifactBacked: true}
  } catch {
    return fallback('正文文件读取或完整性校验未通过，暂时无法预览。可重新读取，或尝试下载。')
  }
}
