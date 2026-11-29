import React, {useCallback, useEffect, useRef, useState} from 'react'
import {Menu, X} from 'lucide-react'
import {createRoot} from 'react-dom/client'
import toast, {Toaster} from 'react-hot-toast'
import MarkdownViewer from './pages/HomePage/components/MarkdownViewer'
import {useTaskStore, type Task} from './store/taskStore'
import './index.css'
import './PurposeBridge.css'
import SourceReference from './SourceReference'
import SavedSourcePicker from './SavedSourcePicker'
import type {SavedVideoSource} from './savedSources'
import PurposeConversation from './PurposeConversation'
import DocumentEditor from './DocumentEditor'
import type {ConversationAnswer, ConversationAdmission} from './purposeConversationSession'
import type {ChatMode} from './pages/HomePage/components/ChatPanelView'
import type {BoundExplanation} from './ExplanationView'
import {parseContentTarget, replaceContentTarget} from './savedContentLink'
import {artifactDownloadPath, readArtifactMarkdown} from './artifactReading.mjs'
import {restoreSubmission, submissionRequest, recoveryReady, type Submission} from './submissionRecovery'
import {taskEntries, contentGroups, groupContainsSelection, taskStateLabel as stateLabel, taskDisplayLabel, taskSearchText, sourceDisplayTitle, videoPartLabel, taskDocumentTitle, resolveTaskSelection, contentForSelection, recoveryActions, isUncertain, submissionBlocked, restoreTaskDraft, availableRetrySource, catalogRefreshKeys, type SourceIdentity, type TaskSelection, type TaskEntry} from './taskPresentation'

type OutputKind = 'structured_notes' | 'source_answer' | 'method_list'
type Source = SavedVideoSource & SourceIdentity
type Flow = {flow_id: string; source_job_id?: string; notes_job_id?: string; bvid?: string; page?: number; created_at?: string; saved_at?: string; user_request: string; output_kind?: OutputKind; goal_led?: boolean; state: string; source_state?: string; notes_state?: string; result_available?: boolean; error_code?: string | null}
type Artifact = {file_id: string; name: string; size: number; sha256: string; media_type: string; download_url: string}
type Job = {document_editable?: boolean; artifacts?: Artifact[]; can_reconcile?: boolean; remote_cancel_state?: 'requesting' | 'requested' | 'confirmed' | 'unknown'; generation_model?: string; goal_led?: boolean; explanations?: BoundExplanation[]; solution_status?: 'ready' | 'partial' | 'needs_clarification' | 'unsupported'; solution_gaps?: {kind: string; required: boolean; description: string}[]; revision_note?: string; revision_instruction?: string; followup?: {parent_job_id: string; expected_parent_fingerprint: string}; job_id: string; request_id?: string; source_id?: string; master_id?: string; output_kind: OutputKind; user_request: string; state: string; source_url: string; created_at?: string; result?: {markdown: string; transcript: Task['transcript']; audio_meta: Task['audioMeta']}; bvid?: string; page?: number; formal_task: false; completed: false; vision_state?: string | null; vision_note?: string | null; error_code?: string | null; result_available?: boolean; read_unverified?: boolean; local_edits_available?: boolean; revision?: {root_job_id: string; version: number; parent_job_id?: string | null; record_fingerprint: string}}
type BridgeState = {platform_runtime?: {configured: boolean; ready: boolean; error_code?: string | null}; scope_id?: string; flows: Flow[]; jobs: Job[]; sources?: Source[]}
class BridgeApiError extends Error {code?: string; status?: number; admission?: string}
const PENDING_KEY = 'vaa-purpose-pending-v2'
const DRAFT_KEY = 'vaa-purpose-draft-v2'
const REVISION_DRAFT_KEY = 'vaa-purpose-revision-drafts-v1'
const RETURN_KEY = 'vaa-purpose-return-v2'
type PresentedTask = TaskEntry<Flow, Job>
const desktop = (window as Window & {videoAssistantDesktop?: {openCompanion?: () => Promise<void>}}).videoAssistantDesktop
function sessionValue(key: string) { try { return (desktop ? localStorage : sessionStorage).getItem(key) } catch { return null } }
function storeSession(key: string, value?: unknown) {
  try {
    const storage = desktop ? localStorage : sessionStorage
    if (value === undefined) storage.removeItem(key)
    else storage.setItem(key, JSON.stringify(value))
  } catch { /* Storage is optional; backend history remains authoritative. */ }
}
const kinds: {value: OutputKind; label: string; prompt: string}[] = [
  {value: 'structured_notes', label: '笔记', prompt: '写下希望整理的内容、结构或边界'},
  {value: 'source_answer', label: '回答问题', prompt: '写下关于这个视频的问题'},
  {value: 'method_list', label: '操作步骤', prompt: '写下希望提取或整理的操作步骤'},
]
const activeStates = new Set(['queued', 'extracting', 'building', 'running'])
function errorMessage(cause: unknown, fallback: string) {
  const messages: Record<string, string> = {
    platform_runtime_not_verified: '处理后台尚未连接或未就绪，请检查后台连接；已有内容仍可读取和保存。',
    platform_scope_not_supported: '当前工作流暂不支持画面处理，尚未开始读取或生成。',
    platform_reconciliation_unconfirmed: '原处理结果仍未确认，请重查状态。',
    platform_reconciliation_not_available: '当前记录暂时无法继续检查，请保留原记录。',
    platform_artifacts_changed: '文件校验未通过，暂时无法下载，请保留原记录。',
    local_session_required: '本机连接尚未建立或已失效。请从启动入口重新打开视频助手；已有内容会保留。',
    model_outcome_unknown: '暂未取得模型响应。',
    model_failed_or_unknown: '本次内容未生成。',
    native_failed_or_unconfirmed: '上一次处理未完成。',
    transcription_failed: '声音转写未完成，暂时没有生成内容。',
    transcription_timeout: '语音转写超时，请重试。',
    speech_key_missing: '暂时无法完成语音转写，请稍后重试。',
    speech_auth_failed: '暂时无法完成语音转写，请稍后重试。',
    speech_balance_insufficient: '暂时无法完成语音转写，请稍后重试。',
    speech_rate_limited: '语音转写服务繁忙，请稍后重试。',
    speech_service_unavailable: '暂时无法完成语音转写，请稍后重试。',
    intake_failed: '视频内容读取未成功，具体原因尚未确认。可以先检查视频链接能否正常打开。',
    platform_request_failed: '视频信息或音轨请求未成功，具体原因尚未确认。可以先检查视频能否在浏览器打开。',
    identity_stream_cid_mismatch: '暂时无法读取这个视频的声音。',
    audio_stream_unavailable: '暂未获取到这个视频的声音。',
    previous_run_unconfirmed: '上一次处理已中断。',
    output_source_changed: '这份成果的来源或内容校验未通过，暂时不能读取。请保留记录，不要继续修改这份成果。',
    output_not_ready: '这份内容还不能读取。请先查看处理进度。',
    output_not_found: '没有找到这份已保存内容，请重新选择。',
    notes_unavailable: '目前没有可读取的正文，请查看处理记录。',
    outputs_busy: '正在处理另一项任务。请先等待，或取消当前任务后再提交。',
    model_text_permission_required: '请先确认本次允许将文字材料发送给模型服务。',
    model_key_missing: '请先在模型设置中填写 API Key；已有内容仍可读取。',
    model_auth_failed: 'DeepSeek 密钥不可用，请在设置中更新。',
    model_balance_insufficient: 'DeepSeek 余额不足，补充后重试。',
    model_rate_limited: '模型服务暂时限制了请求频率。请稍后重新提交，不要连续点击。',
    embedded_component_missing: '本地处理组件不完整，请修复或重新安装应用；个人资料仍保留。',
    embedded_execution_failed: '视频已读取，稿件生成失败。',
    outcome_unknown: '这次处理是否完成尚未确认。请先重查状态，避免重复提交。',
    source_literal_unverified: '部分技术名称无法从已有材料确认，这次结果未保存。',
    source_review_invalid: '来源复核未能得到可用的修正，这次结果未保存。',
    source_review_unavailable: '暂时无法进行来源复核，这次结果未保存。',
    source_inference_unverified: '结果仍含有无法确认的推测，这次未保存。',
    source_insufficient_for_exact_request: '现有材料不足以提供你要求的全部准确名称或参数，这次未保存为操作稿。可以改为整理已确认的信息，或补充材料后继续。',
    invalid_document_request: '正文不能为空，且不能超过 2 MiB。',
    document_parent_changed: '内容已更新，请重新打开后编辑。',
    document_request_conflict: '保存内容已变化，请重新打开后编辑。',
    document_not_editable: '这份内容暂时无法直接编辑。',
    document_write_failed: '保存失败，请检查磁盘空间后重试。',
    revision_parent_changed: '原稿已发生变化，请重新选择并核对后再修改。',
    revision_parent_superseded: '已有更新的版本，请先选择新版本再修改。',
    output_request_conflict: '这次请求与已记录的内容不一致。请先查看处理记录，不要重复提交。',
    invalid_followup_request: '这次追问没有对应的已保存内容，请重新打开原内容后继续。',
    followup_parent_changed: '所接续的内容已变化或暂时不可用，请重新打开核对。',
    followup_context_limit: '这段对话已达到本机长度上限。已有内容会保留，可以就同一视频独立提问。',
  }
  if (cause instanceof Error) {
    const code = (cause as Error & {code?: string}).code || cause.message
    if (messages[code]) return messages[code]
    if (cause instanceof TypeError && /fetch|network/i.test(cause.message)) {
      return '暂时无法连接本机服务。请从启动入口打开视频助手，再检查连接。'
    }
    if (/[\u3400-\u9fff]/.test(cause.message)) return cause.message
  }
  return fallback
}
async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/bridge/${path}`, {...options, credentials: 'same-origin', headers: {'Content-Type': 'application/json', ...options.headers}, cache: 'no-store'})
  const value = await response.json().catch(() => ({})) as Record<string, unknown>
  if (!response.ok) {
    const message = [value.detail, value.error].find(item => typeof item === 'string')
    const error = new BridgeApiError(typeof message === 'string' ? message : '请求失败，请重试。')
    const code = value.error_code || value.code
    if (typeof code === 'string') error.code = code
    error.status = response.status
    if (typeof value.admission === 'string') error.admission = value.admission
    throw error
  }
  return value as T
}
function contentLabel(job: Job) { return job.goal_led ? '内容' : kindLabel(job.output_kind) }
function kindLabel(kind?: OutputKind) { return kinds.find(item => item.value === kind)?.label || '用途待确认' }
function savedVideoTitle(sourceId: string | undefined, sources: Source[]) {
  return sourceDisplayTitle(sources.find(source => source.source_id === sourceId), 'B 站视频')
}
function savedJobTime(job: Job) {
  const time = Date.parse(job.created_at || '')
  return Number.isFinite(time) ? time : 0
}
function savedJobDate(job: Job) {
  const time = savedJobTime(job)
  return time ? new Date(time).toLocaleString('zh-CN', {year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false}) : ''
}
function remoteCancelMessage(state?: Job['remote_cancel_state']) {
  if (state === 'confirmed') return '后台已确认停止。'
  if (state === 'requested') return '已请求后台取消，尚未确认停止。'
  if (state === 'requesting') return '正在请求后台取消，尚未确认停止。'
  if (state === 'unknown') return '后台取消结果未确认。'
  return ''
}
function PurposeBridge() {
  const linkTargetRef = useRef<string | null>(parseContentTarget(location.search))
  const askTargetRef = useRef(new URLSearchParams(location.search).get('ask') === '1' ? linkTargetRef.current : null)
  const flowParams = new URLSearchParams(location.search).getAll('flow')
  const requestedFlowId = flowParams.length === 1 && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(flowParams[0]) ? flowParams[0].toLowerCase() : ''
  const linkTargetRetryPendingRef = useRef(false)
  const linkTargetRetryUsedRef = useRef(false)
  const [platformRuntime, setPlatformRuntime] = useState<BridgeState['platform_runtime']>()
  const runtimeBlocked = platformRuntime?.configured === true && platformRuntime.ready !== true
  const runtimeHint = '处理后台尚未连接或未就绪，请检查后台连接；已有内容仍可读取和保存。'
  const [reconciling, setReconciling] = useState('')
  const [checkingRuntime, setCheckingRuntime] = useState(false)
  const checkingRuntimeRef = useRef(false)
  const [connected, setConnected] = useState(false)
  const [stateLoaded, setStateLoaded] = useState(false)
  const [flows, setFlows] = useState<Flow[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [savedQuery, setSavedQuery] = useState('')
  const [selectedCandidate, setSelectedCandidate] = useState<Job | null>(null)
  const readingTask = useTaskStore(state => state.tasks.find(task => task.id === state.currentTaskId))
  const [candidateLoading, setCandidateLoading] = useState(false)
  const [candidateError, setCandidateError] = useState('')
  const [readingNotice, setReadingNotice] = useState('')
  const [readingDocumentId, setReadingDocumentId] = useState('')
  const [sources, setSources] = useState<Source[]>([])
  const [inputMode, setInputMode] = useState<'link' | 'saved'>('link')
  const [source, setSource] = useState('')
  const [sourceId, setSourceId] = useState('')
  const [navOpen, setNavOpen] = useState(false)
  const [editorOpen, setEditorOpen] = useState(false)
  const [viewport, setViewport] = useState(() => window.innerWidth)
  const navRef = useRef<HTMLElement>(null)
  const auxRef = useRef<HTMLElement>(null)
  const mainRef = useRef<HTMLElement>(null)
  const topRef = useRef<HTMLElement>(null)
  const scrollPositions = useRef(new Map<string, number>())
  const revisionDrafts = useRef<Record<string, {instruction: string}>>({})
  const [conversationOpen, setConversationOpen] = useState(false)
  const [conversationMode, setConversationMode] = useState<ChatMode>('half')
  const [request, setRequest] = useState('')
  const [allowLocalVideo, setAllowLocalVideo] = useState(false)
  const [allowModelImages, setAllowModelImages] = useState(false)
  const [useSavedVisuals, setUseSavedVisuals] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [selected, setSelected] = useState('')
  const [pendingId, setPendingId] = useState('')
  const [submission, setSubmission] = useState<Submission | null>(null)
  const [pendingAbsentId, setPendingAbsentId] = useState('')
  const pendingAbsentRef = useRef('')
  const authorityBusyRef = useRef(false)
  const recoveringSubmission = useRef(false)
  const [conversationPrefill, setConversationPrefill] = useState<{parent: string; question: string; fingerprint?: string} | null>(null)
  const openedPrefill = useRef<typeof conversationPrefill>(null)
  const [view, setView] = useState<TaskSelection>(() => linkTargetRef.current !== null ? {kind: 'content', id: linkTargetRef.current} : requestedFlowId ? {kind: 'task', id: requestedFlowId} : {kind: 'auto', id: ''})
  const viewRef = useRef(view)
  const scopeRef = useRef('')
  const hydratedRef = useRef(false)
  const submissionRef = useRef<Submission | null>(null)
  const revisionRetryRef = useRef<{id: string; parent: string; instruction: string} | null>(null)
  const revisionDraftRef = useRef<{parent: string; instruction: string} | null>(null)
  const [documentCopied, setDocumentCopied] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [revisionInstruction, setRevisionInstruction] = useState('')
  const [documentEditing, setDocumentEditing] = useState(false)
  const [savingDocument, setSavingDocument] = useState(false)
  const [error, setError] = useState(() => linkTargetRef.current === '' ? '无法打开这条成果。请从「我的内容」选择。' : '')
  const [canceling, setCanceling] = useState('')
  const polling = useRef<Promise<void> | null>(null)
  const catalogLoadedRef = useRef(false)
  const catalogAvailableRef = useRef(new Set<string>())
  const selectedRef = useRef(selected)
  const candidateRef = useRef<Job | null>(null)
  const candidateRequestRef = useRef(0)
  const candidateLoadIdRef = useRef('')
  const revisionParentRef = useRef('')
  const pendingRef = useRef(pendingId)
  const submissionLock = useRef('')
  const clearGrants = () => { setAllowLocalVideo(false); setAllowModelImages(false); setUseSavedVisuals(false) }
  function saveRevisionDraft() {
    if (revisionParentRef.current) revisionDrafts.current[revisionParentRef.current] = {instruction: revisionInstruction}
  }
  function changeView(next: TaskSelection) {
    saveRevisionDraft()
    if (mainRef.current) scrollPositions.current.set(viewRef.current.kind + ':' + viewRef.current.id, mainRef.current.scrollTop)
    setNavOpen(false); setEditorOpen(false); setDocumentEditing(false)
    viewRef.current = next; setView(next); setConversationOpen(false); setConversationPrefill(null); setError(''); setDocumentCopied(false)
    const params = new URLSearchParams(location.search); params.delete('content'); params.delete('flow'); params.delete('ask')
    askTargetRef.current = null
    if (next.kind === 'task') params.set('flow', next.id)
    if (next.kind === 'content') params.set('content', next.id)
    history.replaceState(null, '', `${location.pathname}${params.size ? `?${params}` : ''}`)
    if (next.kind !== 'content') {
      selectedRef.current = ''; setSelected(''); candidateRequestRef.current += 1
      candidateRef.current = null; candidateLoadIdRef.current = ''; setSelectedCandidate(null); setCandidateError(''); setCandidateLoading(false)
      useTaskStore.setState({tasks: [], currentTaskId: ''})
    }
  }
  function updateSubmission(next: Submission) {
    submissionRef.current = next; setSubmission(next)
    if (next.state !== 'rejected') storeSession(PENDING_KEY, {scope_id: scopeRef.current, ...next})
  }
  function setPendingAbsence(id: string) {pendingAbsentRef.current = id; setPendingAbsentId(id)}
  function clearPending() { pendingRef.current = ''; setPendingId(''); setPendingAbsence(''); storeSession(PENDING_KEY) }
  function rememberDraft() {
    if (!scopeRef.current) return
    storeSession(RETURN_KEY, {scope_id: scopeRef.current, ...viewRef.current})
    storeSession(DRAFT_KEY, {scope_id: scopeRef.current, source, request, inputMode, sourceId})
    saveRevisionDraft()
    storeSession(REVISION_DRAFT_KEY, {scope_id: scopeRef.current, drafts: revisionDrafts.current})
  }

  useEffect(() => {
    if (!desktop) return
    window.addEventListener('pagehide', rememberDraft)
    return () => window.removeEventListener('pagehide', rememberDraft)
  })

  useEffect(() => {
    const resize = () => { setViewport(window.innerWidth); if (window.innerWidth >= 1000) setNavOpen(false) }
    window.addEventListener('resize', resize)
    return () => window.removeEventListener('resize', resize)
  }, [])
  useEffect(() => {
    const frame = requestAnimationFrame(() => { if (mainRef.current) mainRef.current.scrollTop = scrollPositions.current.get(view.kind + ':' + view.id) || 0 })
    return () => cancelAnimationFrame(frame)
  }, [view.kind, view.id, selectedCandidate?.job_id])
  useEffect(() => {
    const panel = navOpen && viewport < 1000 ? navRef.current : (conversationOpen || editorOpen) ? auxRef.current : null
    const overlay = panel === navRef.current || viewport < 1100
    if (!panel) return
    panel.inert = false
    const previous = document.activeElement as HTMLElement | null
    const background: HTMLElement[] = []
    if (overlay) {
      if (topRef.current) background.push(topRef.current)
      if (panel === navRef.current && mainRef.current) background.push(mainRef.current)
      else {
        if (navRef.current) background.push(navRef.current)
        let branch: HTMLElement = panel
        while (branch.parentElement && branch !== mainRef.current) {
          for (const sibling of Array.from(branch.parentElement.children)) if (sibling !== branch && sibling instanceof HTMLElement && !sibling.classList.contains('vaa-aux-backdrop')) background.push(sibling)
          branch = branch.parentElement
        }
      }
    }
    background.forEach(element => { element.inert = true })
    const focusable = () => Array.from(panel.querySelectorAll<HTMLElement>('button, input, textarea, select, a[href], summary, [tabindex="0"]')).filter(element => !element.closest('[hidden]') && !element.hasAttribute('disabled') && element.getClientRects().length)
    const frame = requestAnimationFrame(() => focusable()[0]?.focus())
    const keys = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); setNavOpen(false); setConversationOpen(false); setEditorOpen(false) }
      if (overlay && event.key === 'Tab') {
        const items = focusable(); const first = items[0]; const last = items[items.length - 1]
        if (event.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { event.preventDefault(); last?.focus() }
        else if (!event.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { event.preventDefault(); first?.focus() }
      }
    }
    document.addEventListener('keydown', keys)
    return () => { cancelAnimationFrame(frame); document.removeEventListener('keydown', keys); background.forEach(element => {element.inert = false}); if (navRef.current) navRef.current.inert = window.innerWidth < 1000; if (previous?.isConnected) previous.focus({preventScroll: true}) }
  }, [navOpen, conversationOpen, editorOpen, viewport, selectedCandidate?.job_id])

  const displayCandidate = useCallback((job: Job, markdown: string, artifactBacked: boolean, notice = '') => {
    setReadingNotice(notice)
    setReadingDocumentId(artifactBacked || !job.artifacts?.length ? job.job_id : '')
    const revisionParent = `${job.job_id}:${job.revision?.record_fingerprint || ''}`
    if (revisionParentRef.current !== revisionParent) {
      revisionParentRef.current = revisionParent
      setRevisionInstruction(revisionDrafts.current[revisionParent]?.instruction || '')
      const draft = revisionDraftRef.current
      if (draft?.parent === job.job_id) {
        setRevisionInstruction(draft.instruction)
        revisionDraftRef.current = null
        setEditorOpen(true)
      }
      setError('')
    }
    candidateRef.current = job
    setSelectedCandidate(job)
    const task: Task & {formData: Task['formData'] & {style: string}} = {
      id: job.job_id, status: 'SUCCESS',
      markdown: artifactBacked ? markdown : markdown.split('(/bridge/assets/').join('(/api/bridge/assets/'),
      transcript: job.result!.transcript, audioMeta: job.result!.audio_meta || {}, createdAt: job.created_at || '',
      formData: {model_name: 'generation_engine' in job && job.generation_engine === 'local_exact_edits_with_bilinote_save' ? '本地修改' : job.generation_model || '模型未记录', style: '', provider_id: 'configured-provider', video_url: job.source_url, platform: 'bilibili', quality: '', screenshot: false, link: false},
    }
    useTaskStore.setState({tasks: [task], currentTaskId: job.job_id})
  }, [])

  const readCandidate = useCallback(async (jobId: string, retry = false) => {
    if (!jobId || (!retry && candidateLoadIdRef.current === jobId)) return
    const requestNo = ++candidateRequestRef.current
    candidateLoadIdRef.current = jobId
    candidateRef.current = null
    setSelectedCandidate(null)
    setCandidateError('')
    setReadingNotice('')
    setReadingDocumentId('')
    setCandidateLoading(true)
    useTaskStore.setState({tasks: [], currentTaskId: ''})
    try {
      const job = await api<Job>(`outputs/${encodeURIComponent(jobId)}`)
      if (requestNo !== candidateRequestRef.current || selectedRef.current !== jobId) return
      if (job.job_id !== jobId || !job.result || typeof job.result.markdown !== 'string') {
        throw new Error('服务未返回经过核验的成果正文。')
      }
      const reading = await readArtifactMarkdown({...job, result: job.result})
      // Attachment reads may finish after another saved item was selected.
      if (requestNo !== candidateRequestRef.current || selectedRef.current !== jobId) return
      displayCandidate(job, reading.markdown, reading.artifactBacked, reading.notice)
    } catch (cause: unknown) {
      if (requestNo === candidateRequestRef.current && selectedRef.current === jobId) {
        candidateRef.current = null
        setCandidateError(`当前结果不可读取：${errorMessage(cause, '读取核验失败')}`)
      }
    } finally {
      if (requestNo === candidateRequestRef.current) setCandidateLoading(false)
    }
  }, [displayCandidate])

  const refresh = useCallback(async (force = false) => {
    if (polling.current) {
      if (!force) return polling.current
      await polling.current.catch(() => {})
      if (polling.current) return polling.current
    }
    const update = (async () => {
      try {
        let value = await api<BridgeState>(catalogLoadedRef.current ? 'state?include_sources=false' : 'state')
        const availableKeys = (snapshot: BridgeState) => catalogRefreshKeys(
          Array.isArray(snapshot.jobs) ? snapshot.jobs : [],
          Array.isArray(snapshot.flows) ? snapshot.flows : []
        )
        const nextAvailable = availableKeys(value)
        if (catalogLoadedRef.current && nextAvailable.some(key => !catalogAvailableRef.current.has(key))) {
          value = await api<BridgeState>('state')
        }
        const nextFlows = Array.isArray(value.flows) ? value.flows : []
        const nextJobs = Array.isArray(value.jobs) ? value.jobs : []
        if (scopeRef.current && value.scope_id !== scopeRef.current) {
          // Imported libraries are a new scope, not permission to revive an old draft.
          hydratedRef.current = false; revisionDrafts.current = {}; revisionParentRef.current = ''; clearPending(); submissionRef.current = null; setSubmission(null)
          setSource(''); setRequest(''); setSourceId(''); setInputMode('link'); setSources([]); catalogLoadedRef.current = false; catalogAvailableRef.current.clear(); clearGrants(); changeView({kind: 'auto', id: ''})
        }
        scopeRef.current = value.scope_id || ''
        if (!hydratedRef.current) {
          hydratedRef.current = true
          const draft = restoreTaskDraft(sessionValue(DRAFT_KEY), scopeRef.current)
          if (draft) { setSource(draft.source); setRequest(draft.request); setInputMode(draft.inputMode || 'link'); setSourceId(draft.sourceId || '') }
          try {
            const saved = JSON.parse(sessionValue(REVISION_DRAFT_KEY) || 'null')
            if (saved?.scope_id === scopeRef.current && saved.drafts && typeof saved.drafts === 'object') {
              for (const [key, value] of Object.entries(saved.drafts)) {
                const d = value as Record<string, unknown>
                if (d && typeof d.instruction === 'string' && d.instruction.length <= 4000) revisionDrafts.current[key] = {instruction: d.instruction}
              }
            }
          } catch { /* Invalid UI memory cannot authorize an action. */ }
          try {
            const target = JSON.parse(sessionValue(RETURN_KEY) || 'null')
            if (target?.scope_id === scopeRef.current && viewRef.current.kind === 'auto') {
              if (target.kind === 'new') changeView({kind: 'new', id: ''})
              else if (['content', 'task'].includes(target.kind) && /^[0-9a-f-]{36}$/i.test(target.id)) changeView({kind: target.kind, id: target.id})
            }
          } catch { /* Only a same-scope display target may be restored. */ }
          storeSession(RETURN_KEY); storeSession(DRAFT_KEY)
          const restored = restoreSubmission(sessionValue(PENDING_KEY), scopeRef.current)
          if (restored) {
            pendingRef.current = restored.id; setPendingId(restored.id); updateSubmission(restored)
            if (viewRef.current.kind === 'auto') changeView({kind: 'task', id: restored.id})
          }
        }
        if (Array.isArray(value.sources)) {
          setSources(value.sources)
          catalogLoadedRef.current = true
          for (const key of [...nextAvailable, ...availableKeys(value)]) catalogAvailableRef.current.add(key)
        }
        setPlatformRuntime(value.platform_runtime)
        if (value.platform_runtime?.configured) {
          setAllowLocalVideo(false); setAllowModelImages(false); setUseSavedVisuals(false)
        }
        setFlows(nextFlows); setJobs(nextJobs); setStateLoaded(true)
        if (pendingRef.current && (nextFlows.some(flow => flow.flow_id === pendingRef.current) || nextJobs.some(job => job.job_id === pendingRef.current))) {
          if (submissionLock.current === pendingRef.current) {
            submissionLock.current = ''; setSubmitting(false)
          }
          clearPending(); submissionRef.current = null; setSubmission(null)
        } else if (recoveryReady(submissionRef.current, Boolean(scopeRef.current && Array.isArray(value.jobs) && Array.isArray(value.flows)), Boolean(submissionLock.current), nextFlows, nextJobs)) {
          setPendingAbsence(submissionRef.current!.id)
        } else {setPendingAbsence('')}
        const selectedAtResponse = selectedRef.current
        const available = nextJobs.filter(job => job.state === 'available')
        const entries = taskEntries(nextFlows, nextJobs)
        authorityBusyRef.current = submissionBlocked('', entries)
        const nextView = resolveTaskSelection(viewRef.current, entries)
        if (nextView !== viewRef.current) { viewRef.current = nextView; setView(nextView) }
        const chosen = contentForSelection(nextView, entries)
        if (chosen !== selectedAtResponse) {
          setConversationOpen(false)
          setDocumentEditing(false)
          selectedRef.current = chosen
          candidateRequestRef.current += 1
          candidateLoadIdRef.current = ''
          candidateRef.current = null
          setSelectedCandidate(null)
          setCandidateError('')
          setCandidateLoading(false)
          revisionParentRef.current = ''
          setError('')
          setSelected(chosen)
          setRevisionInstruction('')

          useTaskStore.setState({tasks: [], currentTaskId: ''})
        }
        if (linkTargetRef.current && available.some(job => job.job_id === linkTargetRef.current) && linkTargetRetryPendingRef.current && !linkTargetRetryUsedRef.current && candidateRef.current?.job_id !== linkTargetRef.current) {
          linkTargetRetryPendingRef.current = false
          linkTargetRetryUsedRef.current = true
          void readCandidate(linkTargetRef.current, true)
        }
        if (chosen && !candidateRef.current && candidateLoadIdRef.current !== chosen) {
          if (linkTargetRef.current === chosen && !available.some(job => job.job_id === chosen)) linkTargetRetryPendingRef.current = true
          void readCandidate(chosen)
        }
        if (chosen && nextView.kind === 'task') replaceContentTarget(chosen)
      } finally { polling.current = null }
    })()
    polling.current = update
    return update
  }, [readCandidate])

  useEffect(() => {
    let alive = true
    const token = new URLSearchParams(location.hash.slice(1)).get('token')
    if (token) history.replaceState(null, '', `${location.pathname}${location.search}`)
    const start = token ? api('session', {method: 'POST', body: JSON.stringify({token})}) : refresh()
    start.then(() => { if (alive) setConnected(true) }).catch((cause: unknown) => { if (alive) setError(errorMessage(cause, '连接本机服务失败')) })
    return () => { alive = false }
  }, [refresh])
  const pollActive = Boolean(pendingId || submitting || jobs.some(job => activeStates.has(job.state)) || flows.some(flow => activeStates.has(flow.state)))
  useEffect(() => {
    if (!connected) return
    let timer: number | undefined; let alive = true
    const clearTimer = () => { if (timer !== undefined) window.clearTimeout(timer); timer = undefined }
    const schedule = () => { clearTimer(); if (alive && !document.hidden) timer = window.setTimeout(tick, pollActive ? 2000 : 30000) }
    const tick = async () => {
      if (!alive || document.hidden) return
      try { await refresh() } catch (cause: unknown) { if (alive) setError(errorMessage(cause, '读取状态失败')) }
      finally { schedule() }
    }
    const visibilityChanged = () => { clearTimer(); if (!document.hidden) void tick() }
    document.addEventListener('visibilitychange', visibilityChanged)
    void tick()
    return () => { alive = false; clearTimer(); document.removeEventListener('visibilitychange', visibilityChanged) }
  }, [connected, refresh, pollActive])

  const selectedJob = selectedCandidate?.job_id === selected && selectedCandidate.result?.markdown ? selectedCandidate : null
  useEffect(() => {
    if (!selectedJob || selectedJob.job_id !== askTargetRef.current || !selectedJob.revision?.record_fingerprint
      || !sources.some(item => item.source_id === selectedJob.source_id)) return
    askTargetRef.current = null
    const url = new URL(location.href)
    url.searchParams.delete('ask')
    history.replaceState(null, '', url)
    setEditorOpen(false); setConversationMode('half'); setConversationOpen(true)
  }, [selectedJob, sources])
  useEffect(() => {
    if (!selectedJob || conversationPrefill?.parent !== selectedJob.job_id || openedPrefill.current === conversationPrefill ||
        !sources.some(item => item.source_id === selectedJob.source_id)) return
    openedPrefill.current = conversationPrefill
    setEditorOpen(false); setConversationMode('half'); setConversationOpen(true)
    if (conversationPrefill.fingerprint && conversationPrefill.fingerprint !== selectedJob.revision?.record_fingerprint) {
      setError('所接续的原内容已更新。请先核对当前正文，再提交这次追问。')
    }
  }, [selectedJob, sources, conversationPrefill])
  const explanations = Array.isArray(selectedJob?.explanations) ? selectedJob.explanations : []
  const reader = selectedJob
    ? <div className="vaa-purpose-reader"><MarkdownViewer key={selectedJob.job_id} status="success" content="" embedded allowMindmap={false} allowTranscript={false} inlineExplanations={explanations}/></div>
    : null

  async function dispatchSubmission(snapshot: Submission): Promise<ConversationAdmission> {
    const payload = submissionRequest(snapshot)
    if (!payload || submissionLock.current || !scopeRef.current) {
      return {status: 'rejected', message: '无法恢复原请求，请先核对处理记录。'}
    }
    const requestId = snapshot.id
    pendingRef.current = requestId; setPendingId(requestId); submissionLock.current = requestId
    setPendingAbsence(''); updateSubmission({...snapshot, state: 'submitting', message: undefined, error_code: undefined})
    setSubmitting(true)
    let outcome: ConversationAdmission = {status: 'unknown'}
    try {
      const response = await api<{flow_id?: string; job_id?: string}>(payload.endpoint, {method: 'POST', body: JSON.stringify(payload.body)})
      if ((snapshot.mode === 'link' ? response.flow_id : response.job_id) !== requestId) throw new Error('服务尚未确认本次提交，请重查状态。')
      if (pendingRef.current === requestId) updateSubmission({...snapshot, state: 'accepted', message: undefined, error_code: undefined})
      outcome = {status: 'accepted'}
    } catch (cause: unknown) {
      const rejected = cause instanceof BridgeApiError && (cause.admission === 'rejected_before_create' || cause.status === 422)
      const message = errorMessage(cause, rejected ? '本次请求没有开始处理，可以修改后再提交。' : '提交结果尚未确认，正在查询原请求。')
      if (pendingRef.current === requestId) {
        if (rejected) clearPending()
        updateSubmission({...snapshot, state: rejected ? 'rejected' : 'unknown', error_code: cause instanceof BridgeApiError ? cause.code : undefined, message})
      }
      outcome = {status: rejected ? 'rejected' : 'unknown', message}
    } finally {
      if (submissionLock.current === requestId) { submissionLock.current = ''; setSubmitting(false) }
      // Only a fresh successful read after submission settles can make absence actionable.
      void refresh(true).catch(() => {})
    }
    return outcome
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (runtimeBlocked) { setError(runtimeHint); return }
    if (!stateLoaded || !scopeRef.current || !request.trim() || submitting || submissionLock.current || submissionBlocked(pendingRef.current, entries)) return
    if (inputMode === 'link' && !source.trim()) return
    if (inputMode === 'saved' && !sources.some(item => item.source_id === sourceId)) return
    if (freshSavedVisualIncomplete) { setError('按需查看画面需要同时允许本机读取和发送给模型；也可取消已勾选项，只用已保存的文字。'); return }
    linkTargetRef.current = null
    linkTargetRetryPendingRef.current = false
    linkTargetRetryUsedRef.current = false
    replaceContentTarget()
    const requestId = crypto.randomUUID()
    const snapshot: Submission = {id: requestId, mode: inputMode, source, sourceId, request, state: 'submitting',
      visual: {allowLocalVideo, allowModelImages, useSavedVisuals}}
    changeView({kind: 'task', id: requestId}); storeSession(DRAFT_KEY); clearGrants()
    await dispatchSubmission(snapshot)
  }
  async function reviseSelectedJob(event: React.FormEvent) {
    event.preventDefault()
    if (!selectedJob?.revision?.record_fingerprint || submitting || submissionLock.current || submissionBlocked(pendingRef.current, entries) || activeStates.has(selectedJob.state)) return
    const currentParent = candidateRef.current
    if (selectedRef.current !== selectedJob.job_id || currentParent?.job_id !== selectedJob.job_id || currentParent.revision?.record_fingerprint !== selectedJob.revision.record_fingerprint) {
      setError('所选成果已变化，请重新选择并核对后再修改。')
      return
    }
    if (runtimeBlocked) { setError(runtimeHint); return }
    if (!revisionInstruction.trim()) return
    linkTargetRef.current = null
    linkTargetRetryPendingRef.current = false
    linkTargetRetryUsedRef.current = false
    replaceContentTarget()
    const requestId = crypto.randomUUID()
    const snapshot: Submission = {id: requestId, mode: 'revision', source: selectedJob.source_url, sourceId: selectedJob.source_id || '', request: revisionInstruction, state: 'submitting',
      parentId: selectedJob.job_id, parentFingerprint: selectedJob.revision.record_fingerprint}
    revisionRetryRef.current = {id: requestId, parent: selectedJob.job_id, instruction: revisionInstruction}
    changeView({kind: 'task', id: requestId})
    await dispatchSubmission(snapshot)
  }
  async function downloadJob(job: Job) {
    if (selectedRef.current !== job.job_id || candidateRef.current?.job_id !== job.job_id) {
      setError('当前结果尚未读取核验，不能下载。')
      return
    }
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(job.job_id)) { setError('成果编号无效，无法下载。'); return }
    setError('')
    try {
      const response = await fetch(`/api/bridge/notes/${job.job_id}/download`, {credentials: 'same-origin', cache: 'no-store'})
      if (!response.ok) { const value = await response.json().catch(() => ({})) as Record<string, unknown>; const error = new BridgeApiError(typeof value.detail === 'string' ? value.detail : `下载失败（HTTP ${response.status}）`); if (typeof value.error_code === 'string') error.code = value.error_code; throw error }
      const disposition = response.headers.get('Content-Disposition') || ''
      const declaredName = disposition.match(/filename\*?=(?:UTF-8''|")?([^;"]+)/i)?.[1]
      const filename = declaredName ? decodeURIComponent(declaredName.trim()) : `${contentLabel(job)}.md`
      const url = URL.createObjectURL(await response.blob()); const link = document.createElement('a'); link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (cause: unknown) { setError(errorMessage(cause, '成果下载失败')) }
  }
  async function checkPlatformConnection() {
    if (!runtimeBlocked || checkingRuntimeRef.current) return
    checkingRuntimeRef.current = true; setCheckingRuntime(true); setError('')
    try {
      const value = await api<NonNullable<BridgeState['platform_runtime']>>('platform/check', {method: 'POST', body: JSON.stringify({})})
      setPlatformRuntime(value)
    } catch (cause: unknown) { setError(errorMessage(cause, runtimeHint)) }
    finally { checkingRuntimeRef.current = false; setCheckingRuntime(false) }
  }
  async function reconcileJob(job: Job) {
    if (!job.can_reconcile || reconciling) return
    setReconciling(job.job_id); setError('')
    try {
      await api('reconcile', {method: 'POST', body: JSON.stringify({job_id: job.job_id})})
      await refresh()
    } catch (cause: unknown) { setError(errorMessage(cause, '原处理结果仍未确认，请保留记录。')) }
    finally { setReconciling('') }
  }
  async function cancelTask(entry: PresentedTask) {
    const flow = entry.flow && activeStates.has(entry.flow.state) && !isUncertain(entry) ? entry.flow : null
    if (!flow && !entry.job) return
    const payload = flow ? {flow_id: flow.flow_id} : {job_id: entry.job!.job_id}
    setCanceling(entry.id); setError('')
    try {
      const result = await api<Flow | Job>('cancel', {method: 'POST', body: JSON.stringify(payload)})
      await refresh(true)
      if (result.state === 'cancel_requested' || 'remote_cancel_state' in result && result.remote_cancel_state === 'requested') toast('已提交取消请求')
      else if (result.state === 'canceled') toast.success('已取消处理')
      else if (result.state === 'available') toast('任务已经完成')
      else if (activeStates.has(result.state)) toast.error('取消未完成，请重试')
      else toast('任务已结束')
    } catch (cause: unknown) { setError(errorMessage(cause, '暂时无法取消，请稍后重试。')) }
    finally { setCanceling('') }
  }

  async function submitQuestion(id: string, question: string, parent: ConversationAnswer, basis: ConversationAnswer): Promise<ConversationAdmission> {
    if (runtimeBlocked) return {status: 'rejected', message: runtimeHint}
    const current = candidateRef.current
    if (selectedRef.current !== basis.job_id || current?.revision?.record_fingerprint !== basis.revision?.record_fingerprint) {
      return {status: 'rejected', message: '正在阅读的内容已变化，请在新内容中提问。'}
    }
    if (submissionLock.current || submitting || submissionBlocked(pendingRef.current, entries)) {
      return {status: 'rejected', message: '正在处理另一项任务，请先等待或取消它。'}
    }
    const snapshot: Submission = {id, mode: 'question', source: '', sourceId: parent.source_id || '', request: question, state: 'submitting',
      parentId: parent.job_id, parentFingerprint: parent.revision?.record_fingerprint}
    clearGrants()
    return dispatchSubmission(snapshot)
  }
  async function cancelQuestion(id: string) {
    await api('cancel', {method: 'POST', body: JSON.stringify({job_id: id})})
    await refresh()
  }

  const entries = taskEntries(flows, jobs)
  const visibleEntries: PresentedTask[] = [...entries]
  if (submission && submission.state !== 'rejected' && !entries.some(entry => entry.id === submission.id || entry.job?.job_id === submission.id)) visibleEntries.unshift({id: submission.id, state: 'unknown', user_request: submission.request, error_code: submission.error_code})
  const groups = contentGroups(visibleEntries)
  const currentRecord = view.kind === 'task' ? entries.find(entry => entry.id === view.id) : undefined
  const currentSubmission = !currentRecord && view.kind === 'task' && submission?.id === view.id ? submission : null
  const currentTask: PresentedTask | undefined = currentRecord || (currentSubmission ? {id: currentSubmission.id, state: currentSubmission.state === 'rejected' ? 'failed' : 'unknown', user_request: currentSubmission.request, error_code: currentSubmission.error_code} : undefined)
  const selectedSource = sources.find(item => item.source_id === sourceId)
  const freshSavedVisualIncomplete = inputMode === 'saved' && !useSavedVisuals && allowLocalVideo !== allowModelImages
  const canRevise = Boolean(selectedJob && selectedJob.state === 'available' && selectedJob.revision?.record_fingerprint)
  function chooseJob(next: string) {
    if (!jobs.some(job => job.job_id === next && job.state === 'available')) return
    if (selectedRef.current === next) { setNavOpen(false); return }
    linkTargetRef.current = null
    linkTargetRetryPendingRef.current = false
    linkTargetRetryUsedRef.current = false
    changeView({kind: 'content', id: next})
    selectedRef.current = next
    setSelected(next)
    setConversationOpen(false)
    setRevisionInstruction('')

    revisionParentRef.current = ''
    setError('')
    void readCandidate(next, true)
  }

  const dispatchBlocked = submissionBlocked(pendingId, entries)
  const submitHint = runtimeBlocked ? runtimeHint : submitting ? '正在提交，请稍候。' : pendingId ? '上次提交尚待确认，请先查看处理记录。'
    : dispatchBlocked ? '请先等待正在处理的任务，或取消它后再提交。'
    : inputMode === 'link' && !source.trim() ? '请填写视频链接。'
      : inputMode === 'saved' && !selectedSource ? '先选择一个已读取的视频。'
        : !request.trim() ? '写下希望怎样处理这段视频。'
          : freshSavedVisualIncomplete ? '查看画面需要同时允许读取和发送，或取消已选项。' : ''
  const savedTerms = savedQuery.normalize('NFKC').toLowerCase().trim().split(/\s+/).filter(Boolean)
  const matchingGroups = groups.filter(group => savedTerms.every(term => group.entries.some(entry =>
    taskSearchText(entry, savedVideoTitle(entry.job?.source_id || entry.flow?.source_job_id, sources)).includes(term))))
  const auxiliaryOpen = conversationOpen || editorOpen
  const selectedTitle = selectedJob ? taskDocumentTitle(selectedJob, savedVideoTitle(selectedJob.source_id, sources),
    readingDocumentId === selectedJob.job_id && readingTask?.id === selectedJob.job_id && typeof readingTask.markdown === 'string' ? readingTask.markdown : '') : ''
  function openComposer() {
    linkTargetRef.current = null; linkTargetRetryPendingRef.current = false; linkTargetRetryUsedRef.current = false
    clearGrants(); changeView({kind: 'new', id: ''})
    window.setTimeout(() => document.getElementById('vaa-source')?.focus(), 0)
  }
  function openEditor() { setConversationOpen(false); setEditorOpen(true) }
  async function saveDocument(document: {request_id: string; expected_parent_fingerprint: string; markdown: string}) {
    const job = candidateRef.current
    if (!job || selectedRef.current !== job.job_id || job.revision?.record_fingerprint !== document.expected_parent_fingerprint) {
      throw new Error('内容已更新，请重新打开后编辑。')
    }
    setSavingDocument(true)
    try {
      const saved = await api<Job>('documents', {method: 'POST', body: JSON.stringify({job_id: job.job_id, ...document})})
      if (saved.job_id !== job.job_id || !saved.result || typeof saved.result.markdown !== 'string' || !saved.revision?.record_fingerprint) throw new Error('保存失败，请重试。')
      if (selectedRef.current === job.job_id) {
        // Save returns the persisted document. A second read could unmount
        // the editor and lose its draft on a transient connection failure.
        candidateRequestRef.current += 1
        candidateLoadIdRef.current = job.job_id
        setCandidateLoading(false); setCandidateError('')
        displayCandidate(saved, saved.result.markdown, Boolean(saved.artifacts?.length))
        setDocumentEditing(false)
      }
    } catch (cause) {
      throw new Error(errorMessage(cause, '保存失败，请重试。'))
    } finally { setSavingDocument(false) }
  }

  function askAboutSelected() {
    if (!selectedJob?.source_id || !selectedJob.revision?.record_fingerprint || !sources.some(item => item.source_id === selectedJob.source_id)) return
    setEditorOpen(false); setConversationOpen(true); setConversationMode('half')
  }
  async function retryConnection() {
    setError('')
    try { await refresh(); setConnected(true) } catch (cause: unknown) { setError(errorMessage(cause, '暂时未能建立连接，请从启动入口重新打开。')) }
  }
  async function recheckStatus() {
    if (refreshing) return
    setRefreshing(true); setError('')
    try { await refresh(true); toast.success('状态已刷新') }
    catch (cause) { setError(errorMessage(cause, '暂时无法更新进度，请稍后重查。')) }
    finally { setRefreshing(false) }
  }
  function chooseTask(entry: PresentedTask) {
    linkTargetRef.current = null; linkTargetRetryPendingRef.current = false; linkTargetRetryUsedRef.current = false
    changeView({kind: 'task', id: entry.id})
  }
  function retryTask(entry: PresentedTask) {
    if (!recoveryActions(entry).retry) return
    const snapshot = submissionRef.current?.id === entry.id ? submissionRef.current : null
    const followup = entry.job?.followup || (snapshot?.mode === 'question' && snapshot.parentId
      ? {parent_job_id: snapshot.parentId, expected_parent_fingerprint: snapshot.parentFingerprint} : null)
    if (followup) {
      if (!entries.some(item => item.job?.job_id === followup.parent_job_id && item.state === 'available')) {
        setError('原答复暂时不可读取，不能改为独立任务重试。请重新打开原答复。')
        return
      }
      chooseJob(followup.parent_job_id)
      setConversationPrefill({parent: followup.parent_job_id, question: snapshot?.request || entry.user_request,
        fingerprint: followup.expected_parent_fingerprint})
      return
    }
    const savedRevision = revisionRetryRef.current?.id === entry.id ? revisionRetryRef.current : null
    const parent = savedRevision?.parent || entry.job?.revision?.parent_job_id || (snapshot?.mode === 'revision' ? snapshot.parentId : undefined)
    if (parent) {
      if (!entries.some(item => item.job?.job_id === parent && item.state === 'available')) {
        setError('原稿暂时不可读取，不能改为独立任务重试。')
        return
      }
      const instruction = savedRevision?.instruction || entry.job?.revision_instruction || snapshot?.request || ''
      revisionDraftRef.current = {parent, instruction}
      if (selectedRef.current === parent) {setRevisionInstruction(instruction); revisionDraftRef.current = null; openEditor()}
      else chooseJob(parent)
      return
    }
    const savedId = availableRetrySource(entry, snapshot?.sourceId, sources)
    const link = entry.job?.source_url || snapshot?.source || (entry.bvid ? `https://www.bilibili.com/video/${entry.bvid}/?p=${entry.page || 1}` : '')
    setSource(link); setSourceId(savedId); setRequest(entry.user_request)
    setInputMode(savedId ? 'saved' : 'link')
    openComposer()
  }
  async function recoverSubmission(item: Submission) {
    if (recoveringSubmission.current || (runtimeBlocked && submissionRequest(item)) || pendingAbsentRef.current !== item.id) return
    recoveringSubmission.current = true; setRefreshing(true); setError('')
    try {
      // Re-read before the user-requested action; if admission arrived meanwhile, do not replay.
      await refresh(true)
      if (pendingRef.current !== item.id || pendingAbsentRef.current !== item.id || authorityBusyRef.current || submissionLock.current) return
      const original = submissionRef.current
      if (!original || original.id !== item.id || (original.state !== 'unknown' && original.state !== 'accepted')) return
      if (submissionRequest(original)) {
        changeView({kind: 'task', id: original.id})
        await dispatchSubmission(original)
      } else {
        // Old UI records did not retain exact grants/parent: do not guess and replay.
        clearPending(); submissionRef.current = null; setSubmission(null)
        setSource(original.source); setSourceId(original.sourceId); setRequest(original.request)
        const mode = original.sourceId && sources.some(source => source.source_id === original.sourceId) ? 'saved' : 'link'
        setInputMode(mode); openComposer()
        storeSession(DRAFT_KEY, {scope_id: scopeRef.current, source: original.source, sourceId: original.sourceId,
          request: original.request, inputMode: mode})
        setError('旧版提交记录未保存完整授权或原稿关系。原要求已保留，请核对后重新提交或在原稿中继续。')
      }
    } catch (cause) {setError(errorMessage(cause, '暂时无法查询提交记录，请稍后重查。'))}
    finally {recoveringSubmission.current = false; setRefreshing(false)}
  }
  function taskRecord(entry: PresentedTask) {
    const actions = recoveryActions(entry)
    const transient = currentSubmission?.id === entry.id ? currentSubmission : null
    const canRecover = Boolean(transient && pendingAbsentId === transient.id)
    const status = canRecover ? '提交记录暂未找到' : transient ? ({submitting: '正在提交', accepted: '正在获取进度', unknown: '提交结果待确认', rejected: '提交失败'}[transient.state])
      : isUncertain(entry) ? '处理结果待确认' : stateLabel(entry.state, entry.job?.output_kind || entry.flow?.output_kind, entry.job?.goal_led || entry.flow?.goal_led)
    const busy = !canRecover && (activeStates.has(entry.state) || transient?.state === 'submitting' || transient?.state === 'accepted')
    const parentId = entry.job?.revision?.parent_job_id || entry.job?.followup?.parent_job_id || transient?.parentId
    const previous = parentId && entries.some(item => item.job?.job_id === parentId && item.state === 'available') ? parentId : '' 
    return <section className={`vaa-card vaa-current-task${entry.state === 'failed' || actions.retry ? ' has-error' : ''}`} aria-label="当前任务" data-current-flow={entry.flow?.flow_id}>
      <h2 role="status">{status}</h2>
      <p className="vaa-hint">{[savedVideoTitle(entry.job?.source_id || entry.flow?.source_job_id, sources), videoPartLabel(entry.page)].filter(Boolean).join(' · ')}</p>
      <p className="vaa-task-request">{entry.job?.revision_instruction || entry.user_request}</p>
      {canRecover && <p role="status" className="vaa-hint">已查询本机处理记录，暂未找到这次提交。可以恢复原请求。</p>}
      {busy && <div className="vaa-progress" role="progressbar" aria-label={status}><span/></div>}
      {(transient?.message || entry.error_code) && <p className="vaa-task-explanation">{transient?.message || errorMessage(new Error(entry.error_code || ''), '处理未完成。')}</p>}
      {entry.job?.remote_cancel_state && <p className="vaa-hint" role="status">{remoteCancelMessage(entry.job.remote_cancel_state)}</p>}
      <div className="vaa-actions">
        {actions.reconcile && entry.job && <button type="button" className="vaa-primary" disabled={Boolean(reconciling)} onClick={() => void reconcileJob(entry.job!)}>{reconciling ? '正在检查…' : entry.state === 'canceled' ? '确认后台停止' : '继续检查'}</button>}
        {(actions.refresh || transient && transient.state !== 'rejected') && <button type="button" className="vaa-secondary" disabled={refreshing} onClick={() => void recheckStatus()}>{refreshing ? '刷新中…' : '刷新状态'}</button>}
        {actions.cancel && (entry.flow || entry.job) && <button type="button" className="vaa-secondary" disabled={Boolean(canceling)} onClick={() => void cancelTask(entry)}>{canceling ? '正在取消…' : '取消处理'}</button>}
        {actions.settings && <a className="vaa-secondary" href="/desktop/settings" onClick={rememberDraft}>检查模型设置</a>}
        {canRecover && transient && <button type="button" className="vaa-primary" disabled={refreshing || Boolean(runtimeBlocked && submissionRequest(transient)) || submitting || submissionBlocked('', entries)} onClick={() => void recoverSubmission(transient)}>{submissionRequest(transient) ? '按原编号重新提交' : '恢复原要求'}</button>}
        {actions.retry && <button type="button" className="vaa-primary" onClick={() => retryTask(entry)}>{entry.job?.followup || transient?.mode === 'question' ? '继续原追问' : '重新处理'}</button>}
        {previous && <button type="button" className="vaa-secondary" onClick={() => chooseJob(previous)}>打开之前保存的内容</button>}
        {actions.changeVideo && <button type="button" className="vaa-secondary" onClick={() => {setSource(''); setSourceId(''); setInputMode('link'); setRequest(entry.user_request); openComposer()}}>更换视频</button>}
      </div>
    </section>
  }
  return <div className="vaa-app">
    <Toaster/>
    <header ref={topRef} className="vaa-topbar"><div className="vaa-brand-row"><button type="button" className="vaa-secondary vaa-nav-toggle" aria-label="打开我的内容" aria-expanded={navOpen} onClick={() => {setEditorOpen(false); setConversationOpen(false); setNavOpen(true)}}><Menu size={18}/></button><h1 className="vaa-brand">视频助手</h1></div><div className="vaa-brand-row">{desktop?.openCompanion && <button type="button" className="vaa-secondary" onClick={() => desktop.openCompanion?.().catch(() => setError('没能打开桌宠，请再试一次。'))}>桌宠</button>}<a className="vaa-secondary" href="/desktop/settings" onClick={rememberDraft}>设置</a></div></header>
    <div className="vaa-layout">
      {navOpen && viewport < 1000 && <div className="vaa-backdrop" onClick={() => setNavOpen(false)}/>}
      <aside ref={navRef} className={'vaa-sidebar' + (navOpen ? ' is-open' : '')} aria-label="我的内容" role={viewport < 1000 ? 'dialog' : undefined} aria-modal={viewport < 1000 && navOpen ? true : undefined} inert={viewport < 1000 && !navOpen}>
        <div className="vaa-nav-heading"><h2>我的内容</h2><button type="button" className="vaa-secondary vaa-nav-toggle" aria-label="关闭我的内容" onClick={() => setNavOpen(false)}><X size={18}/></button></div>
        <button type="button" className="vaa-primary vaa-new-task" onClick={openComposer} disabled={!connected}>新建任务</button>
        {(groups.length > 0 || savedQuery) && <label className="vaa-saved-search"><span className="sr-only">搜索我的内容</span><input type="search" value={savedQuery} onChange={event => setSavedQuery(event.target.value)} placeholder="搜索我的内容"/></label>}
        {!connected ? null : !stateLoaded ? <p className="vaa-sidebar-empty" role="status">正在读取…</p> : matchingGroups.length === 0 ? <p className="vaa-sidebar-empty">{savedTerms.length ? '没有匹配的内容。' : '还没有任务。'}{savedTerms.length > 0 && <button type="button" className="vaa-secondary" onClick={() => setSavedQuery('')}>清空搜索</button>}</p> : <nav className="vaa-history-list" aria-label="我的内容">{matchingGroups.map(group => {
          const entry = group.entry
          const chosen = groupContainsSelection(group, view) && !(group.latest.id !== entry.id && view.kind === 'task' && view.id === group.latest.id)
          return <div key={group.rootId} className="vaa-history-group"><button type="button" className={'vaa-history-item' + (chosen ? ' is-selected' : '')} aria-current={chosen ? 'true' : undefined} onClick={() => entry.state === 'available' && entry.job ? chooseJob(entry.job.job_id) : chooseTask(entry)}>
            <span className="vaa-history-title">{taskDocumentTitle(entry, savedVideoTitle(entry.job?.source_id || entry.flow?.source_job_id, sources))}</span>
            <span className="vaa-history-summary">{entry.user_request}</span>
            <span className={'vaa-history-meta' + (entry.state === 'failed' ? ' is-failed' : '')}>{taskDisplayLabel(entry)}</span>
          </button>
          {group.latest.id !== entry.id && <button type="button" className={'vaa-history-revision' + (view.kind === 'task' && view.id === group.latest.id ? ' is-selected' : '')} aria-current={view.kind === 'task' && view.id === group.latest.id ? 'true' : undefined} onClick={() => chooseTask(group.latest)}>修改：{taskDisplayLabel(group.latest)} · 查看记录</button>}
          </div>
        })}</nav>}
      </aside>
      <main ref={mainRef} className="vaa-main">
        {!connected ? <section className="vaa-card vaa-empty" aria-label="连接视频助手"><h2>连接尚未建立</h2><p role="status">{error || '正在检查本机连接…'}</p><button type="button" className="vaa-secondary" onClick={() => void retryConnection()}>重新检查连接</button></section> : <>
          {runtimeBlocked && <p role="status" className="vaa-message is-warning">{runtimeHint} <button type="button" className="vaa-secondary" disabled={checkingRuntime} onClick={() => void checkPlatformConnection()}>{checkingRuntime ? '正在检查…' : '重查连接'}</button></p>}
          {error && <p role="alert" className="vaa-message is-error">{error} <button type="button" className="vaa-secondary" disabled={refreshing} onClick={() => void recheckStatus()}>刷新状态</button></p>}
          {pendingId && (view.kind !== 'task' || view.id !== pendingId) && <p className="vaa-message is-warning" role="status">有一项提交正在确认中。<button type="button" className="vaa-secondary" onClick={() => changeView({kind: 'task', id: pendingId})}>查看这次提交</button></p>}
          {view.kind === 'auto' && <section className="vaa-card" role="status">正在读取处理记录…</section>}
          {view.kind === 'task' && currentTask?.state !== 'available' && (currentTask ? taskRecord(currentTask) : <section className="vaa-card vaa-current-task"><h2 role="status">暂未找到任务</h2><div className="vaa-actions"><button type="button" className="vaa-secondary" disabled={refreshing} onClick={() => void recheckStatus()}>刷新状态</button></div></section>)}
          {view.kind === 'new' && <section id="vaa-composer" className="vaa-card vaa-composer">
            <h2 className="vaa-composer-title">新建任务</h2>
            <form onSubmit={submit}>
              <section className="vaa-form-section">
                {sources.length > 0 && <fieldset className="vaa-choice-row"><legend className="sr-only">视频来源</legend>
                  <label><input type="radio" name="source-mode" checked={inputMode === 'link'} onChange={() => {setInputMode('link'); clearGrants()}}/>新视频链接</label>
                  <label><input type="radio" name="source-mode" checked={inputMode === 'saved'} onChange={() => {setInputMode('saved'); clearGrants()}}/>已读取的视频</label>
                </fieldset>}
                {inputMode === 'link' ? <label className="vaa-field"><span>B站视频链接</span><input id="vaa-source" type="text" inputMode="url" value={source} onChange={event => {setSource(event.target.value); clearGrants()}} required maxLength={4000} placeholder="粘贴视频链接或 B 站分享文字"/></label> : <SavedSourcePicker sources={sources} value={sourceId} onChange={nextSourceId => {setSourceId(nextSourceId); clearGrants()}}/>}
              </section>
              <label className="vaa-field"><span>处理要求</span><textarea id="vaa-request" rows={3} value={request} onChange={event => setRequest(event.target.value)} required maxLength={4000} placeholder="想了解什么，或希望整理成什么？"/></label>
              {!platformRuntime?.configured && <details className="vaa-optional"><summary>画面分析</summary>
                {inputMode === 'saved' && selectedSource?.saved_visual_available && <label className="vaa-consent"><input type="checkbox" checked={useSavedVisuals} onChange={event => {setUseSavedVisuals(event.target.checked); setAllowLocalVideo(false); setAllowModelImages(event.target.checked)}}/><span>使用已保存的画面</span></label>}
                {!useSavedVisuals && <label className="vaa-consent"><input type="checkbox" checked={allowLocalVideo && allowModelImages} onChange={event => {setAllowLocalVideo(event.target.checked); setAllowModelImages(event.target.checked)}}/><span>分析视频画面</span></label>}
              </details>}
              <div className="vaa-submit-row"><button className="vaa-primary" type="submit" disabled={Boolean(submitHint)}>开始处理</button></div>
              {(dispatchBlocked || freshSavedVisualIncomplete) && <p className="vaa-hint" role="status">{submitHint}</p>}
            </form>
          </section>}
          {(view.kind === 'content' || view.kind === 'task' && currentTask?.state === 'available') && <section id="vaa-result" className="vaa-result" aria-label="当前结果">
            {selected && candidateLoading && <div className="vaa-card" role="status">正在读取所选内容…</div>}
            {selected && candidateError && <div className="vaa-message is-error" role="alert">{candidateError} <button type="button" className="vaa-secondary" onClick={() => void readCandidate(selected, true)}>重新读取</button></div>}
            {selectedJob ? <>
              <header className="vaa-result-head"><div><h2>{selectedTitle}</h2><p className="vaa-document-meta">{[savedVideoTitle(selectedJob.source_id, sources), videoPartLabel(selectedJob.page), contentLabel(selectedJob)].filter(Boolean).join(' · ')}{savedJobDate(selectedJob) && <> · <time dateTime={selectedJob.created_at}>{savedJobDate(selectedJob)}</time></>}</p></div><div className="vaa-result-actions" role="toolbar" aria-label="文档操作">
                <button type="button" className="vaa-secondary" onClick={() => {void navigator.clipboard.writeText(String(useTaskStore.getState().getCurrentTask()?.markdown || selectedJob.result?.markdown || '')).then(() => setDocumentCopied(true), () => setError('复制未成功，请重试。'))}}>{documentCopied ? '已复制' : '复制正文'}</button>
                {selectedJob.source_id && sources.some(item => item.source_id === selectedJob.source_id) && <button type="button" className="vaa-secondary" disabled={runtimeBlocked || submitting || dispatchBlocked || savingDocument} onClick={askAboutSelected}>继续提问</button>}
                {selectedJob.document_editable && <button type="button" className="vaa-secondary" disabled={savingDocument || documentEditing} onClick={() => setDocumentEditing(true)}>编辑</button>}
                {canRevise && <button type="button" className="vaa-secondary" disabled={savingDocument} onClick={openEditor}>AI 修改</button>}
                <button type="button" className="vaa-primary" onClick={() => void downloadJob(selectedJob)}>下载</button>
              </div></header>
              <details className="vaa-hint"><summary>查看本次要求</summary><p>{selectedJob.user_request}</p></details>
              {selectedJob.solution_status && selectedJob.solution_status !== 'ready' && <div className="vaa-message is-warning" role="status"><strong>{selectedJob.solution_status === 'unsupported' ? '这次要求暂时无法完成' : selectedJob.solution_status === 'needs_clarification' ? '还需要确认一件事' : '目前只能完成一部分'}</strong>{selectedJob.solution_gaps?.map((gap, index) => <p key={index}>{gap.description}</p>)}</div>}
              {selectedJob.revision_note && !explanations.length && selectedJob.result?.markdown.includes('/bridge/assets/') && <p className="vaa-hint">插图未随文字修改更新。</p>}
              {['frames_unavailable', 'outcome_unknown', 'invalid_visual_reply', 'rejected'].includes(selectedJob.vision_state || '') && <p role="status" className="vaa-hint">画面分析未完成。</p>}
              <div className={`vaa-reading-workspace${auxiliaryOpen ? ' is-aux-open' : ''}${conversationOpen && conversationMode === 'full' ? ' is-expanded' : ''}`}>
              <div className="vaa-reading-column">
              {readingNotice && <p className="vaa-message is-warning" role="status">{readingNotice} <button type="button" className="vaa-secondary" onClick={() => void readCandidate(selected, true)}>重新读取</button></p>}
              {documentEditing && selectedJob.document_editable && selectedJob.revision
                ? <DocumentEditor key={`${selectedJob.job_id}:${selectedJob.revision.record_fingerprint}`}
                    markdown={selectedJob.result!.markdown}
                    fingerprint={selectedJob.revision.record_fingerprint} disabled={submitting || dispatchBlocked || savingDocument}
                    draftKey={desktop && scopeRef.current ? 'vaa-document-draft:' + scopeRef.current + ':' + selectedJob.job_id + ':' + selectedJob.revision.record_fingerprint : undefined}
                    onSave={saveDocument} onClose={() => setDocumentEditing(false)}/>
                : reader}
              {Array.isArray(selectedJob.artifacts) && selectedJob.artifacts.length > 0 && <section className="vaa-hint" aria-label="文件"><strong>文件</strong><ul>{selectedJob.artifacts.map(artifact => {
                const path = artifactDownloadPath(selectedJob.job_id, artifact)
                return <li key={artifact.file_id}>{path ? <a href={path} download>{artifact.name}</a> : <span>{artifact.name}（暂时无法下载）</span>}</li>
              })}</ul></section>}
              <SourceReference key={selectedJob.job_id} segments={selectedJob.result?.transcript?.segments || []} sourceUrl={selectedJob.source_url}/>
              </div>
              {auxiliaryOpen && viewport < 1100 && <div className="vaa-aux-backdrop" onClick={() => {setEditorOpen(false); setConversationOpen(false)}}/>}
              <aside ref={auxRef} className="vaa-auxiliary" hidden={!auxiliaryOpen} aria-label="追问与修改" role={viewport < 1100 ? 'dialog' : undefined} aria-modal={viewport < 1100 && auxiliaryOpen ? true : undefined}>
                <div className="vaa-aux-header"><div className="vaa-actions"><button type="button" className="vaa-secondary" aria-pressed={conversationOpen} disabled={!selectedJob.source_id || !selectedJob.revision?.record_fingerprint || !sources.some(item => item.source_id === selectedJob.source_id)} onClick={askAboutSelected}>追问</button>{canRevise && <button type="button" className="vaa-secondary" aria-pressed={editorOpen} onClick={openEditor}>AI 修改</button>}</div><button type="button" className="vaa-secondary" aria-label="关闭辅助面板" onClick={() => {setEditorOpen(false); setConversationOpen(false)}}><X size={18}/></button></div>
              {canRevise && <section id="vaa-editor" className="vaa-editor" hidden={!editorOpen}><form onSubmit={reviseSelectedJob}>
                <label className="vaa-field"><span>修改要求</span><textarea rows={4} value={revisionInstruction} onChange={event => setRevisionInstruction(event.target.value)} required placeholder="写下需要调整的内容"/></label>
                <button className="vaa-primary" type="submit" disabled={submitting || dispatchBlocked || savingDocument || runtimeBlocked || activeStates.has(selectedJob.state) || !revisionInstruction.trim()}>修改</button>
              </form></section>}
              {selectedJob.source_id && selectedJob.revision?.record_fingerprint && sources.some(item => item.source_id === selectedJob.source_id) && <PurposeConversation
                key={`${selectedJob.job_id}:${selectedJob.revision.record_fingerprint}`} basis={selectedJob} jobs={jobs}
                visible={conversationOpen} initialQuestion={conversationPrefill?.parent === selectedJob.job_id ? conversationPrefill : null} mode={conversationMode} onModeChange={setConversationMode} onClose={() => setConversationOpen(false)}
                blocked={!connected || runtimeBlocked || submitting || dispatchBlocked || savingDocument}
                submit={submitQuestion} read={id => api<ConversationAnswer>(`outputs/${encodeURIComponent(id)}`)} cancel={cancelQuestion} onOpenSaved={chooseJob} onCheckPending={id => changeView({kind: 'task', id})}/>}
              </aside>
              </div>
            </> : !candidateLoading && !candidateError && <p role="status">正在查找所选内容…</p>}
          </section>}
        </>}
      </main>
    </div>
  </div>
}
createRoot(document.getElementById('root')!).render(<PurposeBridge/>)
export default PurposeBridge


