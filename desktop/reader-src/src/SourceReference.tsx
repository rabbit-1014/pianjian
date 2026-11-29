import {useId, useMemo, useState} from 'react'
import {findSourcePassages, formatSourceTime, parseSourceTime, validSourceSegment, videoReferenceUrl, type SourceSegment} from './sourceReferenceModel'

type Props = {segments: readonly SourceSegment[]; sourceUrl: string}
const searchModes = [{value: 'words', label: '按词句'}, {value: 'time', label: '按时间'}] as const

export default function SourceReference({segments, sourceUrl}: Props) {
  const searchGroup = useId()
  const [mode, setMode] = useState<'words' | 'time'>('words')
  const [query, setQuery] = useState('')
  const [visible, setVisible] = useState(6)
  const [showAll, setShowAll] = useState(false)
  const valid = useMemo(() => segments.filter(validSourceSegment), [segments])
  const time = mode === 'time' ? parseSourceTime(query) : null
  const invalidTime = mode === 'time' && Boolean(query.trim()) && time === null
  const found = useMemo(() => findSourcePassages(valid, mode === 'words' ? query : '', time), [valid, mode, query, time])
  const searching = Boolean(query.trim()) && !invalidTime

  function row(segment: SourceSegment, index: number, matched = false) {
    const link = videoReferenceUrl(sourceUrl, segment.start)
    const timeText = `${formatSourceTime(segment.start)}–${formatSourceTime(segment.end)}`
    return <li key={index} className={`vaa-reference-row${matched ? ' is-match' : ''}`}>
      <div className="vaa-reference-time">
        {link ? <a href={link} target="_blank" rel="noopener noreferrer" title="打开这段时间的原视频">{timeText} ↗</a> : <span>{timeText}</span>}
        {matched && <span className="vaa-reference-match">匹配片段</span>}
      </div>
      <p>{segment.text}</p>
    </li>
  }

  return <details className="vaa-reference">
    <summary>查找原文</summary>
    {valid.length === 0 ? <p className="vaa-message">暂无原文。</p> : <>
      <div className="vaa-reference-search">
        <div className="vaa-reference-modes" role="radiogroup" aria-label="查找方式">
          {searchModes.map(({value, label}) => <label key={value}>
            <input type="radio" name={searchGroup} checked={mode === value} onChange={() => {
              setMode(value)
              setQuery('')
              setVisible(6)
              setShowAll(false)
            }}/>
            <span>{label}</span>
          </label>)}
        </div>
        <div className="vaa-field">
          <input type="search" aria-label={mode === 'words' ? '关键词' : '视频时间'} value={query}
            onChange={event => {setQuery(event.target.value); setVisible(6); setShowAll(false)}}
            placeholder={mode === 'words' ? '搜索原文' : '12:30'}/>
        </div>
      </div>
      {invalidTime && <p role="alert" className="vaa-message is-warning">时间格式应为分:秒、时:分:秒或秒数，例如 12:30、1:02:03、750。</p>}
      {searching && <div role="status" className="vaa-hint">{found.hitCount ? `${found.hitCount} 处匹配` : '没有找到匹配内容。'}</div>}
      {searching && found.passages.slice(0, visible).map(passage => <ol key={passage.from} className="vaa-reference-passage">
        {valid.slice(passage.from, passage.to + 1).map((segment, offset) => row(segment, passage.from + offset, passage.matches.includes(passage.from + offset)))}
      </ol>)}
      {searching && found.passages.length > visible && <button type="button" className="vaa-secondary" onClick={() => setVisible(value => value + 6)}>显示更多匹配</button>}
      <div className="vaa-reference-all">
        <button type="button" className="vaa-secondary" aria-expanded={showAll} onClick={() => setShowAll(value => !value)}>{showAll ? '收起完整转写' : `展开完整转写（${valid.length} 段）`}</button>
        {showAll && <ol className="vaa-reference-transcript">{valid.map((segment, index) => row(segment, index))}</ol>}
      </div>
    </>}
  </details>
}
