import {useRef, useState} from 'react'
import {readDocumentDraft, persistDocumentDraft, clearDocumentDraft, documentDraftStorage} from './documentDraft'

type SaveDocument = {request_id: string; expected_parent_fingerprint: string; markdown: string}
type Props = {
  markdown: string
  fingerprint: string
  draftKey?: string
  disabled: boolean
  onSave: (document: SaveDocument) => Promise<void>
  onClose: () => void
}

export default function DocumentEditor({markdown, fingerprint, draftKey, disabled, onSave, onClose}: Props) {
  const [text, setText] = useState(() => readDocumentDraft(documentDraftStorage(), draftKey) ?? markdown)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const attempt = useRef<SaveDocument | null>(null)
  const locked = useRef(false)
  async function save() {
    if (disabled || locked.current || !text.trim() || text === markdown) return
    locked.current = true
    setSaving(true); setError('')
    const body = attempt.current?.markdown === text ? attempt.current : {
      request_id: crypto.randomUUID(), expected_parent_fingerprint: fingerprint, markdown: text,
    }
    attempt.current = body
    try { await onSave(body); clearDocumentDraft(documentDraftStorage(), draftKey) }
    catch (cause) { setError(cause instanceof Error ? cause.message : '保存失败，请重试。') }
    finally { locked.current = false; setSaving(false) }
  }
  return <form className="vaa-document-editor" onSubmit={event => {event.preventDefault(); void save()}}
    onKeyDown={event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {event.preventDefault(); void save()}
    }}>
    <div className="vaa-editor-toolbar">
      <h3>编辑正文</h3>
      <div className="vaa-actions">
        <button className="vaa-secondary" type="button" disabled={saving} onClick={() => {clearDocumentDraft(documentDraftStorage(), draftKey); onClose()}}>取消</button>
        <button className="vaa-primary" type="submit" disabled={disabled || saving || !text.trim() || text === markdown}>{saving ? '正在保存…' : '保存'}</button>
      </div>
    </div>
    <textarea autoFocus className="vaa-document-input" aria-label="正文" value={text}
      disabled={saving} onChange={event => {setText(event.target.value); persistDocumentDraft(documentDraftStorage(), draftKey, markdown, event.target.value)}} spellCheck={false}/>
    {error && <p role="alert" className="vaa-message is-error">{error}</p>}
  </form>
}
