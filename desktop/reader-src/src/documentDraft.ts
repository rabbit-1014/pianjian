type DraftStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null
export function documentDraftStorage(): DraftStorage {
  try {return window.localStorage} catch {return null}
}

export function readDocumentDraft(storage: DraftStorage, key?: string) {
  try {return key ? storage?.getItem(key) ?? null : null} catch {return null}
}
export function clearDocumentDraft(storage: DraftStorage, key?: string) {
  if (!key) return
  try {storage?.removeItem(key)} catch { /* Draft storage is optional. */ }
}
export function persistDocumentDraft(storage: DraftStorage, key: string | undefined, markdown: string, text: string) {
  if (!key) return
  if (text === markdown) {clearDocumentDraft(storage,key); return}
  try {storage?.setItem(key,text)} catch { /* Draft storage is optional. */ }
}
