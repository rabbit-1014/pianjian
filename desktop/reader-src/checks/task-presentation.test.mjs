import {test} from 'node:test'
import assert from 'node:assert/strict'

const presentation = await import('../src/taskPresentation.ts').catch(() => ({}))
const flow = {flow_id: 'flow-1', notes_job_id: 'job-1', state: 'building', user_request: '整理观点', bvid: 'BV1gD421u75J', page: 2}
const failed = {job_id: 'job-1', state: 'failed', user_request: '整理观点', error_code: 'audio_stream_unavailable'}

test('cold open discovers a failed task and keeps its child recovery capability', () => {
  assert.equal(typeof presentation.taskEntries, 'function', 'task presentation is not implemented')
  const rows = presentation.taskEntries([flow], [{...failed, can_reconcile: true}])
  assert.equal(rows.length, 1)
  assert.equal(rows[0].id, 'flow-1')
  assert.equal(rows[0].state, 'failed')
  assert.equal(rows[0].job.can_reconcile, true)
  assert.deepEqual(presentation.resolveTaskSelection({kind: 'auto', id: ''}, rows), {kind: 'task', id: 'flow-1'})
  assert.equal(presentation.recoveryActions(rows[0]).reconcile, true)
  const ordered = presentation.taskEntries([{...flow, saved_at: '2026-11-07T12:00:00Z'}], [{...failed, created_at: '2026-11-01T12:00:00Z'}, {...failed, job_id: 'other', created_at: '2026-11-06T12:00:00Z'}])
  assert.equal(ordered[0].id, 'flow-1', 'flow saved time must not be hidden by its child creation time')
})

test('background completion does not replace a deliberately opened old result or new form', () => {
  assert.equal(typeof presentation.resolveTaskSelection, 'function')
  const rows = presentation.taskEntries([flow], [{...failed, state: 'available'}])
  for (const selection of [{kind: 'content', id: 'old-result'}, {kind: 'new', id: ''}]) {
    assert.deepEqual(presentation.resolveTaskSelection(selection, rows), selection)
  }
  assert.equal(presentation.contentForSelection({kind: 'task', id: 'flow-1'}, rows), 'job-1')
  const canceled = presentation.taskEntries([{...flow, state: 'canceled'}], [{...failed, state: 'available'}])
  assert.equal(presentation.contentForSelection({kind: 'task', id: 'flow-1'}, canceled), '')
  const latestSaved = presentation.taskEntries([{...flow, state: 'failed', saved_at: '2025-01-01T00:00:00Z'}], [{...failed, job_id: 'latest', state: 'available', created_at: '2026-11-07T12:00:00Z'}])
  assert.deepEqual(presentation.resolveTaskSelection({kind: 'auto', id: ''}, latestSaved), {kind: 'content', id: 'latest'})
})

test('pending original submission blocks dispatch; a terminated local task can retry and does not disable unrelated new tasks', () => {
  assert.equal(typeof presentation.submissionBlocked, 'function')
  assert.equal(presentation.submissionBlocked('pending-original-id', []), true)
  const rows = presentation.taskEntries([], [{...failed, state: 'interrupted', error_code: 'previous_run_unconfirmed'}])
  assert.equal(presentation.submissionBlocked('', rows), false)
  assert.equal(presentation.recoveryActions(rows[0]).retry, true)
  assert.equal(presentation.recoveryActions(rows[0]).refresh, false)
  assert.equal(presentation.recoveryActions(rows[0]).cancel, false)
  const [sourceInterrupted] = presentation.taskEntries([{...flow, state: 'interrupted'}], [])
  assert.equal(presentation.recoveryActions(sourceInterrupted).cancel, false, 'a restored flow without a child has no effective cancel route')
  assert.equal(presentation.submissionBlocked('', presentation.taskEntries([], [failed])), false)
  assert.equal(presentation.submissionBlocked('', presentation.taskEntries([{...flow, state: 'extracting'}], [])), true)
})

test('integrity rejection offers change of video rather than ordinary retry', () => {
  assert.equal(typeof presentation.recoveryActions, 'function')
  const [row] = presentation.taskEntries([flow], [{...failed, error_code: 'identity_stream_cid_mismatch'}])
  assert.equal(presentation.recoveryActions(row).retry, false)
  assert.equal(presentation.recoveryActions(row).changeVideo, true)
  const [ordinary] = presentation.taskEntries([], [failed])
  assert.equal(presentation.recoveryActions(ordinary).retry, true)
})

test('drafts require the same scope and discard unused fields', () => {
  const draft = JSON.stringify({scope_id: 'same', source: 'https://www.bilibili.com/video/BV1gD421u75J', request: '原要求', allow_model_text: true, api_key: 'secret'})
  assert.equal(presentation.restoreTaskDraft(draft, 'different'), null)
  assert.deepEqual(presentation.restoreTaskDraft(draft, 'same'), {source: 'https://www.bilibili.com/video/BV1gD421u75J', request: '原要求'})
})

test('content groups use only recorded revision roots and retain every task identity', () => {
  const root = {...failed, state: 'available', revision: {root_job_id: 'job-1', version: 1}}
  const revision = {...root, job_id: 'job-2', revision: {root_job_id: 'job-1', version: 2}, created_at: '2026-11-08T12:00:00Z'}
  const unrelated = {...root, job_id: 'other', revision: {root_job_id: 'other', version: 1}}
  const rows = presentation.taskEntries([flow], [root, revision, unrelated])
  const groups = presentation.contentGroups(rows)
  assert.equal(groups.length, 2)
  const group = groups.find(item => item.rootId === 'job-1')
  assert.deepEqual(group.entries.map(item => item.job.job_id).sort(), ['job-1', 'job-2'])
  assert.equal(group.entry.job.job_id, 'job-2')
  assert.equal(presentation.groupContainsSelection(group, {kind: 'task', id: 'flow-1'}), true)
  assert.equal(presentation.groupContainsSelection(group, {kind: 'content', id: 'job-1'}), true)
  assert.equal(presentation.contentForSelection({kind: 'task', id: 'flow-1'}, rows), 'job-1')
  assert.deepEqual(presentation.resolveTaskSelection({kind: 'content', id: 'job-1'}, rows), {kind: 'content', id: 'job-1'})
})

test('a revision in progress remains discoverable while old versions and canceled parents keep their state', () => {
  const root = {...failed, state: 'available', revision: {root_job_id: 'job-1', version: 1}}
  const child = {...root, job_id: 'revision', state: 'running', revision: {root_job_id: 'job-1', version: 2}}
  const rows = presentation.taskEntries([{...flow, state: 'canceled'}], [root, child])
  const [group] = presentation.contentGroups(rows)
  assert.equal(group.entry.job.job_id, 'revision')
  assert.equal(group.entries.find(item => item.id === 'flow-1').state, 'canceled')
  assert.equal(presentation.contentForSelection({kind: 'task', id: 'flow-1'}, rows), '')
})


test('saved-source draft round trips its mode and identity without restoring grants', () => {
 const raw = JSON.stringify({scope_id:'library', source:'kept link', request:'draft', inputMode:'saved', sourceId:'source-2', allow_model_text:true, allow_model_images:true})
 assert.deepEqual(presentation.restoreTaskDraft(raw,'library'), {source:'kept link', request:'draft', inputMode:'saved', sourceId:'source-2'})
 assert.equal(presentation.restoreTaskDraft(raw,'another-library'), null)
 assert.deepEqual(presentation.restoreTaskDraft(JSON.stringify({scope_id:'library',source:'',request:'draft',inputMode:'forged',sourceId:42}),'library'), {source:'',request:'draft'})
})

test('status search matches the exact uncertain and saved-note labels shown in My Content', () => {
  const [uncertain, saved] = presentation.taskEntries([], [
    {...failed, error_code: 'outcome_unknown', user_request: '整理观点'},
    {...failed, job_id: 'saved-note', state: 'available', output_kind: 'structured_notes', error_code: null, user_request: '整理结构'},
  ])
  assert.equal(presentation.taskDisplayLabel(uncertain), '结果待确认')
  assert.equal(presentation.taskDisplayLabel(saved), '笔记已保存')
  assert.equal(presentation.taskSearchText(uncertain, '课程甲').includes('结果待确认'), true)
  assert.equal(presentation.taskSearchText(saved, '课程乙').includes('笔记已保存'), true)
  assert.equal(presentation.taskSearchText(uncertain, '课程甲').includes('处理失败'), false)
})

test('source identity keeps the collection and part while old source titles remain compatible', () => {
  assert.equal(typeof presentation.sourceDisplayTitle, 'function')
  assert.equal(presentation.sourceDisplayTitle({title: '带字幕版', collection_title: '专注力训练课程', part_title: '带字幕版'}, 'BVfallback'), '专注力训练课程 · 带字幕版')
  assert.equal(presentation.sourceDisplayTitle({title: '旧版完整课程名'}, 'BVfallback'), '旧版完整课程名')
  assert.equal(presentation.sourceDisplayTitle({title: '课程', collection_title: '课程', part_title: '课程'}), '课程')
  assert.equal(presentation.sourceDisplayTitle({title:'BV1gD421u75J', part_title:'P1'}, 'B 站视频'), 'B 站视频')
  assert.equal(presentation.videoPartLabel(1), '')
  assert.equal(presentation.videoPartLabel(2), '第 2 集')
  assert.equal(presentation.sourceDisplayTitle(undefined, 'BVfallback'), 'BVfallback')
})

test('opened document uses its meaningful H1 and ignores fenced examples and generic headings', () => {
  assert.equal(typeof presentation.taskDocumentTitle, 'function')
  const facts = {user_request: '把这个里面的方法变成每天半小时的训练', output_kind: 'structured_notes', goal_led: true}
  const fallback = '专注力课程 · 笔记'
  assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', '# 每天30分钟专注力训练\n\n正文'), '每天30分钟专注力训练')
  for (const fence of ['```md\n# 示例标题\n```', '~~~~markdown\n# 示例标题\n~~~\n# 仍在围栏内\n~~~~']) {
    assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', fence + '\n\n# 每天30分钟训练'), '每天30分钟训练')
  }
  assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', '    # 缩进代码\n正文'), fallback)
  assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', '# 笔记\n\n正文'), fallback)
  assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', '# ' + facts.user_request), fallback)
  assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', '没有标题的旧正文'), fallback)
  assert.equal(presentation.taskDocumentTitle(facts, '专注力课程', '每天30分钟训练\n===\n正文'), '每天30分钟训练')
  assert.notEqual(presentation.taskDocumentTitle(facts, '专注力课程', ''), presentation.taskDocumentTitle({...facts, output_kind: 'method_list'}, '专注力课程', ''))
})

test('document identity comes from the verified reading artifact, not its processing reply', async () => {
  const {readArtifactMarkdown} = await import('../src/artifactReading.mjs')
  const {webcrypto} = await import('node:crypto')
  const jobId = 'a24b98f4-28f0-459d-987a-d1a66d411214'
  const fileId = 'a'.repeat(64)
  const bytes = new TextEncoder().encode('# 每日训练：30分钟执行表\n\n5+10+5+5+5分钟。')
  const sha256 = Buffer.from(await webcrypto.subtle.digest('SHA-256', bytes)).toString('hex')
  const job = {job_id: jobId, output_kind: 'structured_notes', user_request: '把这个里面的方法整理一下', result: {markdown: '# 处理完成\n请查看文件。'}, artifacts: [{file_id: fileId, name: 'routine.md', media_type: 'text/markdown', size: bytes.length, sha256, download_url: `/api/bridge/artifacts/${jobId}/${fileId}`}]}
  const reading = await readArtifactMarkdown(job, async () => new Response(bytes), webcrypto)
  assert.equal(reading.artifactBacked, true)
  assert.equal(presentation.taskDocumentTitle(job, '专注力课程', reading.markdown), '每日训练：30分钟执行表')
  assert.equal(job.result.markdown, '# 处理完成\n请查看文件。')
})


test('failed link retry uses its exact saved source before reading the video again', () => {
  const row = {
    ...failed,
    id: flow.flow_id,
    flow: {...flow, source_job_id: 'read-in-this-task', state: 'failed'},
  }
  const sameVideoOtherRead = {source_id: 'other-read', bvid: flow.bvid, page: flow.page}
  const saved = {source_id: 'read-in-this-task', bvid: flow.bvid, page: flow.page}
  assert.equal(presentation.availableRetrySource(row, undefined, [sameVideoOtherRead, saved]), saved.source_id)
  assert.equal(presentation.availableRetrySource(row, undefined, [sameVideoOtherRead]), '')
  const withChild = {...row, job: {...failed, source_id: 'unavailable-child-source'}}
  assert.equal(presentation.availableRetrySource(withChild, undefined, [saved]), saved.source_id)
})

test('failed local generation uses the saved source for retry; only live or reconcilable work can cancel', () => {
  const child = {...failed, state: 'interrupted', source_id: 'source-1', error_code: 'model_failed_or_unknown'}
  const [entry] = presentation.taskEntries([{...flow, source_job_id: 'source-1'}], [child])
  assert.equal(presentation.isUncertain(entry), false)
  assert.equal(presentation.taskDisplayLabel(entry), '处理已中断')
  assert.deepEqual(presentation.recoveryActions(entry), {
    reconcile: false, refresh: false, cancel: false, retry: true, changeVideo: false, settings: false
  })
  assert.equal(presentation.availableRetrySource(entry, undefined, [{source_id: 'source-1'}]), 'source-1')
  const [remote] = presentation.taskEntries([], [{...child, can_reconcile: true}])
  assert.equal(presentation.recoveryActions(remote).reconcile, true)
  assert.equal(presentation.recoveryActions(remote).retry, false)
  assert.equal(presentation.recoveryActions(remote).cancel, true)
  const [running] = presentation.taskEntries([], [{...child, state: 'running', error_code: null}])
  assert.equal(presentation.recoveryActions(running).cancel, true)
  assert.equal(presentation.recoveryActions(running).retry, false)
  const [uncertain] = presentation.taskEntries([], [{...child, state: 'unknown', error_code: 'outcome_unknown'}])
  assert.equal(presentation.recoveryActions(uncertain).refresh, true)
  assert.equal(presentation.recoveryActions(uncertain).cancel, false)
})

test('saved source discovery refreshes even when generation has failed', () => {
  const keys = presentation.catalogRefreshKeys([
    {...failed, source_id: 'source-1', state: 'interrupted', error_code: 'model_failed_or_unknown'}
  ], [])
  assert.deepEqual(keys, ['source:source-1'])
  assert.deepEqual(presentation.catalogRefreshKeys([{...failed, source_id: 'source-1', state:'available'}],
    [{...flow, state:'available'}]), ['source:source-1','job:job-1','flow:flow-1'])
})