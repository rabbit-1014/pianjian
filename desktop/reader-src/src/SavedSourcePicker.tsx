import {useState} from 'react'
import {filterSavedSources, groupSavedSources, type SavedVideoSource} from './savedSources'
import {sourceDisplayTitle, videoPartLabel} from './taskPresentation'

function duration(source: SavedVideoSource) {
  if (typeof source.duration_seconds !== 'number' || !Number.isFinite(source.duration_seconds) || source.duration_seconds <= 0) return ''
  const total = Math.round(source.duration_seconds), hours = Math.floor(total / 3600)
  const minutes = Math.floor(total % 3600 / 60), seconds = String(total % 60).padStart(2, '0')
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}` : `${minutes}:${seconds}`
}

function readTime(source: SavedVideoSource) {
  const time = source.observed_at ? new Date(source.observed_at) : null
  return time && Number.isFinite(time.getTime()) ? time.toLocaleString('zh-CN', {hour12: false}) : '时间未记录'
}

export default function SavedSourcePicker({sources, value, onChange}: {
  sources: SavedVideoSource[]; value: string; onChange: (sourceId: string) => void;
}) {
  const [query, setQuery] = useState('')
  const groups = groupSavedSources(sources), matches = filterSavedSources(groups, query)
  const chosen = sources.find(source => source.source_id === value)
  const chosenGroup = groups.find(group => group.records.some(source => source.source_id === value))
  return <div className="vaa-source-picker">
    <label className="vaa-field"><span>查找已读取的视频</span>
      <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索视频标题"/>
    </label>
    <div className="vaa-source-options" aria-label="可选择的视频">
      {matches.map(group => {
        const source = group.records[0]
        const details = [videoPartLabel(group.page), duration(source)].filter(Boolean).join(' · ')
        return <button type="button" key={group.key} data-video-key={group.key}
          className={`vaa-source-option${chosenGroup?.key === group.key ? ' is-selected' : ''}`}
          aria-pressed={chosenGroup?.key === group.key}
          onClick={() => onChange(source.source_id)}>
          <strong>{sourceDisplayTitle(source)}</strong>
          {details && <span>{details}</span>}
        </button>
      })}
    </div>
    {matches.length === 0 && <p className="vaa-hint" role="status">{sources.length ? '没有找到匹配的视频，请换个关键词。' : '还没有已读取的视频，请先使用新视频链接。'}</p>}
    {chosen && chosenGroup && <section className="vaa-source-selected" aria-label="已选择的视频">
      <a href={`https://www.bilibili.com/video/${encodeURIComponent(chosen.bvid)}/?p=${chosen.page}`} target="_blank" rel="noreferrer">打开原视频</a>
      {chosenGroup.records.length > 1 && <details className="vaa-source-records"><summary>按日期选择</summary>
        <label className="vaa-field"><span>读取时间</span><select value={value} onChange={event => onChange(event.target.value)}>
          {chosenGroup.records.map((source, index) => <option key={source.source_id} value={source.source_id}>
            {readTime(source)} · 第 {chosenGroup.records.length - index} 次{source.saved_visual_available ? ' · 含画面' : ''}
          </option>)}
        </select></label>
      </details>}
    </section>}
  </div>
}
