export type Submission = {
  id: string; mode: 'link' | 'saved' | 'revision' | 'question'; source: string; sourceId: string; request: string
  state: 'submitting' | 'accepted' | 'unknown' | 'rejected'; error_code?: string; message?: string
  visual?: {allowLocalVideo: boolean; allowModelImages: boolean; useSavedVisuals: boolean}
  parentId?: string; parentFingerprint?: string
}
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const sha256 = /^[0-9a-f]{64}$/

/** Restore only same-library UI memory. An explicit retry, never hydration, may dispatch it. */
export function restoreSubmission(raw: string | null, scopeId: string): Submission | null {
  if (!raw || !scopeId) return null
  try {
    const saved = JSON.parse(raw)
    if (saved?.scope_id !== scopeId || typeof saved.id !== 'string' || !uuid.test(saved.id)
        || !['link','saved','revision','question'].includes(saved.mode)
        || typeof saved.request !== 'string' || saved.request.length > 4000 || !saved.request.trim()
        || typeof saved.source !== 'string' || saved.source.length > 4000
        || typeof saved.sourceId !== 'string' || saved.sourceId.length > 100) return null
    const item: Submission = {id:saved.id, mode:saved.mode, source:saved.source, sourceId:saved.sourceId,
      request:saved.request, state:'unknown'}
    if (saved.visual && ['allowLocalVideo','allowModelImages','useSavedVisuals'].every(key => typeof saved.visual[key] === 'boolean')) {
      item.visual = {allowLocalVideo:saved.visual.allowLocalVideo, allowModelImages:saved.visual.allowModelImages,
        useSavedVisuals:saved.visual.useSavedVisuals}
    }
    if (typeof saved.parentId === 'string' && uuid.test(saved.parentId)
        && typeof saved.parentFingerprint === 'string' && sha256.test(saved.parentFingerprint)) {
      item.parentId = saved.parentId
      item.parentFingerprint = saved.parentFingerprint
    }
    return item
  } catch { return null }
}

export function recoveryReady(submission: Submission | null, authoritative: boolean, submitting: boolean,
  flows: readonly {flow_id: string}[], jobs: readonly {job_id: string}[]): boolean {
  return Boolean(authoritative && !submitting && submission && (submission.state === 'unknown' || submission.state === 'accepted')
    && !flows.some(flow => flow.flow_id === submission.id) && !jobs.some(job => job.job_id === submission.id))
}

/** Build the identical POST including the original permission decisions and immutable request ID. */
export function submissionRequest(item: Submission): {endpoint: string; body: Record<string, unknown>} | null {
  const base = {request_id:item.id, allow_model_text:true}
  if (item.mode === 'revision' || item.mode === 'question') {
    if (!item.parentId || !item.parentFingerprint || !uuid.test(item.parentId) || !sha256.test(item.parentFingerprint)) return null
    const parent = {parent_job_id:item.parentId, expected_parent_fingerprint:item.parentFingerprint}
    if (item.mode === 'revision') return {endpoint:'revisions',body:{...base,...parent,instruction:item.request}}
    if (!uuid.test(item.sourceId)) return null
    return {endpoint:'outputs',body:{...base,source_id:item.sourceId,user_request:item.request,
      output_kind:'source_answer',followup:parent}}
  }
  if (!item.visual) return null // Older versions did not retain the exact authorizations.
  const {allowLocalVideo,allowModelImages,useSavedVisuals} = item.visual
  const output = {...base,user_request:item.request,output_kind:'structured_notes'}
  if (item.mode === 'link') return {endpoint:'flows',body:{...output,source:item.source,allow_local_audio_read:true,
    allow_local_video_read:allowLocalVideo,allow_model_images:allowModelImages}}
  const fresh = !useSavedVisuals && allowLocalVideo && allowModelImages
  return {endpoint:'outputs',body:{...output,source_id:item.sourceId,use_saved_visuals:useSavedVisuals,
    allow_local_video_read:fresh,allow_model_images:useSavedVisuals ? allowModelImages : fresh}}
}
