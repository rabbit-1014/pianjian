export type TaskSelection = {kind: 'auto' | 'new' | 'task' | 'content'; id: string}
export type TaskFacts = {output_kind?: string; goal_led?: boolean; state: string; user_request: string; error_code?: string | null; bvid?: string; page?: number; created_at?: string; saved_at?: string}
export type TaskFlow = TaskFacts & {flow_id: string; notes_job_id?: string; source_job_id?: string}
export type TaskJob = TaskFacts & {job_id: string; source_id?: string; source_url?: string; can_reconcile?: boolean; remote_cancel_state?: string; revision_instruction?: string; revision?: {root_job_id: string; version: number}}
export type TaskEntry<F extends TaskFlow = TaskFlow, J extends TaskJob = TaskJob> = TaskFacts & {id: string; flow?: F; job?: J}

export const processingStates = new Set(['queued', 'extracting', 'building', 'running'])
const unknownCodes = new Set(['outcome_unknown', 'model_outcome_unknown', 'model_failed_or_unknown', 'native_failed_or_unconfirmed', 'previous_run_unconfirmed', 'platform_reconciliation_unconfirmed', 'job_storage_unavailable'])
const completedLocalFailureCodes = new Set(['model_failed_or_unknown', 'native_failed_or_unconfirmed', 'previous_run_unconfirmed', 'model_outcome_unknown'])
const integrityCodes = new Set(['output_source_changed', 'flow_child_mismatch', 'flow_child_unavailable', 'identity_stream_cid_mismatch', 'platform_artifacts_changed', 'output_request_conflict', 'flow_request_conflict'])

export function taskEntries<F extends TaskFlow, J extends TaskJob>(flows: readonly F[], jobs: readonly J[]): TaskEntry<F, J>[] {
  const childIds = new Set(flows.map(flow => flow.notes_job_id))
  const entries: TaskEntry<F, J>[] = flows.map(flow => {
    const job = jobs.find(item => item.job_id === flow.notes_job_id)
    // A canceled parent stays canceled even if a child returns late.
    const facts = flow.state === 'canceled' ? flow : job || flow
    return {...flow, ...facts, id: flow.flow_id, flow, job, created_at: flow.created_at || job?.created_at}
  })
  for (const job of jobs) if (!childIds.has(job.job_id)) entries.push({...job, id: job.job_id, job})
  // Flow records already arrive newest first. Explicit times allow comparison
  // with standalone answers/revisions without making a second state authority.
  const time = (entry: TaskFacts) => Date.parse(entry.saved_at || entry.created_at || '') || 0
  return entries.sort((a, b) => time(b) - time(a))
}

export function isIntegrityFailure(entry: TaskFacts): boolean {
  return integrityCodes.has(entry.error_code || '') || /(?:_mismatch|_integrity_failed|_hash_changed)$/.test(entry.error_code || '')
}

export function isUncertain(entry: TaskEntry): boolean {
  if (entry.state === 'canceled' || entry.state === 'available' || isIntegrityFailure(entry)) return false
  // An interrupted local worker has no pending reconciliation to wait for.
  if (entry.job?.can_reconcile !== true && (entry.state === 'interrupted' ||
      entry.state === 'failed' && completedLocalFailureCodes.has(entry.error_code || ''))) return false
  return ['interrupted', 'unknown'].includes(entry.state) || unknownCodes.has(entry.error_code || '') || entry.state === 'failed' && entry.job?.can_reconcile === true
}

export function resolveTaskSelection(selection: TaskSelection, entries: readonly TaskEntry[]): TaskSelection {
  if (selection.kind !== 'auto') return selection
  const active = entries.find(entry => processingStates.has(entry.state))
  if (active) return {kind: 'task', id: active.id}
  const latest = entries.find(entry => ['failed', 'interrupted', 'unknown', 'available'].includes(entry.state))
  if (!latest) return {kind: 'new', id: ''}
  return latest.state === 'available' && latest.job ? {kind: 'content', id: latest.job.job_id} : {kind: 'task', id: latest.id}
}

export function contentForSelection(selection: TaskSelection, entries: readonly TaskEntry[]): string {
  if (selection.kind === 'content') return selection.id
  const entry = selection.kind === 'task' ? entries.find(item => item.id === selection.id) : undefined
  return entry?.state === 'available' && entry.job ? entry.job.job_id : ''
}

export function submissionBlocked(pendingId: string, entries: readonly TaskEntry[]): boolean {
  return Boolean(pendingId) || entries.some(entry => processingStates.has(entry.state))
}

export function recoveryActions(entry: TaskEntry) {
  const uncertain = isUncertain(entry)
  const integrity = isIntegrityFailure(entry)
  return {
    reconcile: entry.job?.can_reconcile === true,
    refresh: uncertain,
    cancel: processingStates.has(entry.state) || uncertain && entry.job?.can_reconcile === true,
    retry: ['failed', 'interrupted'].includes(entry.state) && !uncertain && !integrity,
    changeVideo: integrity,
    settings: ['model_auth_failed', 'model_key_missing', 'model_balance_insufficient'].includes(entry.error_code || ''),
  }
}

/** Refresh the saved-source catalog when a source reaches a child job, even if its output later fails. */
export function catalogRefreshKeys(jobs: readonly TaskJob[], flows: readonly TaskFlow[]): string[] {
  return [
    ...new Set(jobs.filter(job => job.source_id).map(job => `source:${job.source_id}`)),
    ...jobs.filter(job => job.state === 'available').map(job => `job:${job.job_id}`),
    ...flows.filter(flow => flow.state === 'available').map(flow => `flow:${flow.flow_id}`),
  ]
}

export function availableRetrySource(entry: TaskEntry, submittedSourceId: string | undefined, sources: readonly {source_id: string}[]): string {
  return [entry.job?.source_id, entry.flow?.source_job_id, submittedSourceId]
    .find(id => sources.some(source => source.source_id === id)) ?? ''
}

export function restoreTaskDraft(raw: string | null, scopeId: string): {source: string; request: string; inputMode?: 'link' | 'saved'; sourceId?: string} | null {
  if (!raw || !scopeId) return null
  try {
    const value = JSON.parse(raw)
    if (value?.scope_id !== scopeId || typeof value.source !== 'string' || typeof value.request !== 'string' || value.source.length > 4000 || value.request.length > 4000) return null
    return {source: value.source, request: value.request, ...(value.inputMode === 'link' || value.inputMode === 'saved' ? {inputMode: value.inputMode} : {}), ...(typeof value.sourceId === 'string' && value.sourceId.length <= 100 ? {sourceId: value.sourceId} : {})}
  } catch { return null }
}

export type ContentGroup<F extends TaskFlow = TaskFlow, J extends TaskJob = TaskJob> = {rootId: string; entry: TaskEntry<F, J>; latest: TaskEntry<F, J>; entries: TaskEntry<F, J>[]}
/** A display projection only: callers retain the exact flow/job selection and recovery routes. */
export function contentGroups<F extends TaskFlow, J extends TaskJob>(entries: readonly TaskEntry<F, J>[]): ContentGroup<F, J>[] {
  const groups = new Map<string, ContentGroup<F, J>>()
  for (const entry of entries) {
    const rootId = entry.job?.revision?.root_job_id || entry.job?.job_id || entry.id
    const group = groups.get(rootId)
    if (group) group.entries.push(entry)
    else groups.set(rootId, {rootId, entry, latest: entry, entries: [entry]})
  }
  for (const group of groups.values()) {
    group.entries.sort((a, b) => (b.job?.revision?.version || 1) - (a.job?.revision?.version || 1))
    group.latest = group.entries[0]
    group.entry = group.entries.find(entry => entry.state === 'available' && entry.job) || group.latest
  }
  return [...groups.values()]
}
export function groupContainsSelection(group: ContentGroup, selection: TaskSelection): boolean {
  return group.entries.some(entry => selection.kind === 'content' ? entry.job?.job_id === selection.id : selection.kind === 'task' && entry.id === selection.id)
}


const outputLabels: Record<string, string> = {structured_notes: '笔记', source_answer: '回答问题', method_list: '操作步骤'}

export type SourceIdentity = {title?: string; collection_title?: string; part_title?: string}
export function sourceDisplayTitle(source?: SourceIdentity, fallback = '已读取视频'): string {
  const visibleTitle = (value?: string) => {
    const title = value?.trim()
    return title && !/^(?:BV[0-9a-z]{10}|P\d+)$/i.test(title) ? title : undefined
  }
  const collection = visibleTitle(source?.collection_title)
  const part = visibleTitle(source?.part_title)
  if (collection) return part && part !== collection ? `${collection} · ${part}` : collection
  return visibleTitle(source?.title) || part || fallback
}

export function videoPartLabel(page?: number): string {
  return page && page > 1 ? `第 ${page} 集` : ''
}

/** Inspect only the opened reading document. Never pass a platform processing reply here. */
export function taskDocumentTitle(task: Pick<TaskFacts, 'user_request' | 'output_kind'>, sourceTitle: string, markdown = ''): string {
  const fallback = `${sourceTitle} · ${outputLabels[task.output_kind || ''] || '内容'}`
  let fence: {marker: string; length: number} | undefined
  let previous = ''
  for (const line of markdown.replace(/^\uFEFF/, '').split(/\r?\n/)) {
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line)
    if (fence) {
      if (marker && marker[1][0] === fence.marker && marker[1].length >= fence.length && !marker[2].trim()) fence = undefined
      continue
    }
    if (marker && (marker[1][0] === '~' || !marker[2].includes('`'))) {
      fence = {marker: marker[1][0], length: marker[1].length}
      previous = ''
      continue
    }
    const atx = /^ {0,3}#(?:[ \t]+(.*))?$/.exec(line)
    const heading = atx ? (atx[1] || '').replace(/[ \t]+#+[ \t]*$/, '').trim()
      : /^ {0,3}=+[ \t]*$/.test(line) ? previous : ''
    if (heading) {
      const title = heading.replace(/[*_`]/g, '').trim()
      if (title && title !== task.user_request.trim() && !/^(?:内容|笔记|操作步骤|回答问题|处理结果|处理完成|未命名|无标题|untitled)$/i.test(title)) return title
      return fallback
    }
    previous = /^ {0,3}[^\s#>*+\-]/.test(line) ? line.trim() : ''
  }
  return fallback
}

export function taskStateLabel(state: string, kind?: string, goalLed = false) {
  const label = goalLed ? '内容' : (outputLabels[kind || ''] || '用途待确认')
  if (state === 'queued') return '排队中'
  if (state === 'extracting') return '正在读取视频内容'
  if (state === 'building' || state === 'running') return `正在生成${label}`
  if (state === 'available') return `${label}已保存`
  if (state === 'failed') return '处理失败'
  if (state === 'interrupted') return '处理已中断'
  if (state === 'canceled') return '已取消'
  return '状态待确认'
}

/** The sidebar and its search index must describe the same visible status. */
export function taskDisplayLabel(entry: TaskEntry): string {
  return isUncertain(entry) ? '结果待确认' : taskStateLabel(entry.state, entry.job?.output_kind || entry.flow?.output_kind, entry.job?.goal_led || entry.flow?.goal_led)
}
export function taskSearchText(entry: TaskEntry, sourceTitle: string): string {
  return [entry.user_request, entry.job?.revision_instruction, entry.bvid, entry.page ? 'P' + entry.page : '', sourceTitle, taskDisplayLabel(entry)].join(' ').normalize('NFKC').toLowerCase()
}
