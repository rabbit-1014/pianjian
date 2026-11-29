export type SourceSegment = {start: number; end: number; text: string}
export type SourcePassage = {from: number; to: number; matches: number[]}

export function validSourceSegment(segment: SourceSegment) {
  return Number.isFinite(segment.start) && Number.isFinite(segment.end)
    && segment.start >= 0 && segment.end >= segment.start
    && typeof segment.text === 'string' && Boolean(segment.text.trim())
}

export function parseSourceTime(value: string): number | null {
  const text = value.trim()
  if (!/^\d+(?::\d{1,2}){0,2}(?:\.\d+)?$/.test(text)) return null
  const parts = text.split(':').map(Number)
  if (!parts.every(Number.isFinite) || parts.slice(1).some(part => part >= 60)) return null
  return parts.reduce((total, part) => total * 60 + part, 0)
}

export function formatSourceTime(value: number) {
  const seconds = Math.floor(value)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds / 60) % 60
  const rest = String(seconds % 60).padStart(2, '0')
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${rest}` : `${minutes}:${rest}`
}

export function videoReferenceUrl(source: string, seconds: number): string | null {
  if (!Number.isFinite(seconds) || seconds < 0) return null
  try {
    const original = new URL(source)
    if (original.protocol !== 'https:' || original.username || original.password
      || !['www.bilibili.com', 'bilibili.com'].includes(original.hostname)
      || !/^\/video\/BV[0-9A-Za-z]{10}\/?$/.test(original.pathname)) return null
    const page = original.searchParams.get('p') || '1'
    if (!/^[1-9]\d*$/.test(page)) return null
    const target = new URL(`https://www.bilibili.com${original.pathname}`)
    target.searchParams.set('p', page)
    target.searchParams.set('t', String(Math.floor(seconds)))
    return target.toString()
  } catch {
    return null
  }
}

export function findSourcePassages(segments: readonly SourceSegment[], query: string, seconds: number | null) {
  const normalized = (value: string) => value.trim().replace(/\s+/g, ' ').toLocaleLowerCase()
  const needle = normalized(query)
  const hits: number[][] = []
  if (seconds !== null) {
    segments.forEach((segment, index) => {
      if (validSourceSegment(segment) && Number.isFinite(seconds) && seconds >= segment.start && seconds <= segment.end) hits.push([index])
    })
  } else if (needle) {
    // ASR can break a phrase between adjoining segments. Do not join text
    // across meaningful silence or invalid/out-of-order timestamps.
    let run = ''
    let ranges: {start: number; end: number; index: number}[] = []
    let previous: SourceSegment | undefined
    const searchRun = () => {
      const seen = new Set<string>()
      for (let at = run.indexOf(needle); at !== -1; at = run.indexOf(needle, at + 1)) {
        const indices = ranges.filter(range => range.start < at + needle.length && range.end > at).map(range => range.index)
        const key = indices.join(',')
        if (indices.length && !seen.has(key)) {hits.push(indices); seen.add(key)}
      }
      run = ''; ranges = []; previous = undefined
    }
    const cjk = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u
    segments.forEach((segment, index) => {
      if (!validSourceSegment(segment)) {searchRun(); return}
      if (previous && (segment.start < previous.start || segment.start - previous.end > 1)) searchRun()
      const text = normalized(segment.text)
      // Most languages need a space between separate words; CJK text does not.
      if (run && !cjk.test(run.at(-1) || '') && !cjk.test(text[0])) run += ' '
      const start = run.length
      run += text
      ranges.push({start, end: run.length, index})
      previous = segment
    })
    searchRun()
  }
  const passages: SourcePassage[] = []
  for (const indices of hits) {
    const from = Math.max(0, indices[0] - 1)
    const to = Math.min(segments.length - 1, indices.at(-1)! + 1)
    const previous = passages.at(-1)
    if (previous && from <= previous.to) {
      previous.to = Math.max(previous.to, to)
      previous.matches = [...new Set([...previous.matches, ...indices])]
    } else {
      passages.push({from, to, matches: [...indices]})
    }
  }
  return {hitCount: hits.length, passages}
}