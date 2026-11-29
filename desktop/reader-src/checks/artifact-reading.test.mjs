import {test} from 'node:test'
import assert from 'node:assert/strict'
import {webcrypto} from 'node:crypto'
import {readArtifactMarkdown} from '../src/artifactReading.mjs'

const jobId = 'a24b98f4-28f0-459d-987a-d1a66d411214'
const fileId = 'a'.repeat(64)
const document = '# 完整笔记\n\n## 方法\n这才是所请求的正文。\n'
const bytes = new TextEncoder().encode(document)
const sha256 = Buffer.from(await webcrypto.subtle.digest('SHA-256', bytes)).toString('hex')
const artifact = {file_id: fileId, name: 'notes.md', size: bytes.length, sha256, media_type: 'text/markdown', download_url: `/api/bridge/artifacts/${jobId}/${fileId}`}
const job = {job_id: jobId, result: {markdown: '已更新文件；这是一份处理说明。'}, artifacts: [artifact], revision: {record_fingerprint: 'immutable-parent'}}

test('verified single Markdown attachment becomes the exact reading document without mutating native candidate', async () => {
  const before = JSON.stringify(job)
  const calls = []
  const result = await readArtifactMarkdown(job, async (path, options) => {
    calls.push([path, options])
    return new Response(bytes)
  }, webcrypto)
  assert.equal(result.markdown, document)
  assert.equal(result.artifactBacked, true)
  assert.deepEqual(calls, [[artifact.download_url, {credentials: 'same-origin', cache: 'no-store', redirect: 'error'}]])
  assert.equal(JSON.stringify(job), before)
  for (const artifacts of [[], [{...artifact, name: 'report.pdf', media_type: 'application/pdf'}]]) {
    assert.equal((await readArtifactMarkdown({...job, artifacts}, () => assert.fail('must not fetch'), webcrypto)).markdown, job.result.markdown)
  }
})

test('untrusted paths, ambiguous files and invalid bytes never replace the native reply', async () => {
  let calls = 0
  for (const artifacts of [[{...artifact, download_url: 'https://untrusted.invalid/file.md'}], [{...artifact, download_url: artifact.download_url + '?raw=1'}], [{...artifact, size: 2 * 1024 * 1024 + 1}], [artifact, {...artifact, name: 'other.md'}]]) {
    const result = await readArtifactMarkdown({...job, artifacts}, () => { calls++; assert.fail('must not fetch') }, webcrypto)
    assert.equal(result.markdown, job.result.markdown)
    assert.ok(result.notice, 'explain why actual document is not being shown')
  }
  assert.equal(calls, 0)
  for (const responseBytes of [new TextEncoder().encode(document.replace('方法', '错误')), bytes.slice(1), new Uint8Array([0xff])]) {
    const digest = Buffer.from(await webcrypto.subtle.digest('SHA-256', responseBytes)).toString('hex')
    const metadata = responseBytes[0] === 0xff ? {...artifact, size: 1, sha256: digest} : artifact
    const result = await readArtifactMarkdown({...job, artifacts: [metadata]}, async () => new Response(responseBytes), webcrypto)
    assert.equal(result.markdown, job.result.markdown)
    assert.equal(result.artifactBacked, false)
    assert.ok(result.notice)
  }
})
