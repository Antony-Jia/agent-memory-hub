import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api/client'
import { ProviderBadge } from './ProviderBadge'
import { navigateTo } from '../navigation'
import { LAST_CANVAS, type CanvasHandoffItem, queueCanvasItems, sha256Hex, utf16RangeToCodePointRange } from '../utils/canvasHandoff'

type Category = 'message' | 'tool' | 'file' | 'error' | 'usage' | 'system'
type Filter = 'focused' | 'messages' | 'tools' | 'files' | 'errors' | 'all'

interface Span {
  key: string
  event: any
  children: any[]
  start: number
  end: number
  category: Category
  hasError: boolean
}

interface TimelineScale {
  start: number
  end: number
  duration: number
  map: (ms: number) => number
}

const typeLabels: Record<string, string> = {
  'session.start': 'Session 开始',
  'session.update': 'Session 更新',
  'session.end': 'Session 结束',
  'user.message': '用户消息',
  'assistant.message': 'Assistant 消息',
  'tool.call': '工具调用',
  'tool.result': '工具结果',
  'tool.error': '工具错误',
  'command.exec': '命令执行',
  'file.read': '文件读取',
  'file.write': '文件修改',
  'file.delete': '文件删除',
  'mcp.call': 'MCP 调用',
  'model.change': '模型切换',
  'context.compact': '上下文压缩',
  'task.complete': '任务完成',
  'task.failed': '任务失败',
  'artifact.created': '产物生成',
  'usage.recorded': 'Token 用量',
  unknown: '未知事件',
}

const categoryNames: Record<Category, string> = {
  message: 'MSG',
  tool: 'TOOL',
  file: 'FILE',
  error: 'ERR',
  usage: 'TOK',
  system: 'SYS',
}

const filterLabels: Array<{ id: Filter; label: string }> = [
  { id: 'focused', label: '关键路径' },
  { id: 'messages', label: '消息' },
  { id: 'tools', label: '工具' },
  { id: 'files', label: '文件' },
  { id: 'errors', label: '错误' },
  { id: 'all', label: '全部' },
]

function hideInternalReasoning(value: any): any {
  if (Array.isArray(value)) return value.map(hideInternalReasoning)
  if (!value || typeof value !== 'object') return value
  const hiddenTypes = ['thinking', 'reasoning', 'chain_of_thought']
  if (hiddenTypes.includes(String(value.type || '').toLowerCase())) return '[internal reasoning hidden]'
  const output: Record<string, any> = {}
  for (const [key, item] of Object.entries(value)) {
    output[key] = ['thinking', 'reasoning', 'chain_of_thought', 'internal_reasoning'].includes(key.toLowerCase()) ? '[hidden]' : hideInternalReasoning(item)
  }
  return output
}

function timeMs(event: any): number {
  const value = Date.parse(String(event?.timestamp ?? ''))
  return Number.isNaN(value) ? 0 : value
}

function compareEvents(a: any, b: any): number {
  const delta = timeMs(a) - timeMs(b)
  if (delta !== 0) return delta
  return (a.sequence_no ?? 0) - (b.sequence_no ?? 0)
}

function isContextNoise(event: any): boolean {
  const text = String(event?.content_text ?? '').trimStart().toLowerCase()
  return [
    '# agents.md instructions',
    '<instructions',
    '<environment_context',
    '<codex_apps_client_time_context',
    'the following is the codex agent history',
    'you are codex, an agent based on',
    '<app-context',
    '<multi_agent',
    '<system-reminder',
    '<system_context',
  ].some((prefix) => text.startsWith(prefix))
}

function eventCategory(event: any): Category {
  const type = String(event?.event_type ?? '')
  if (isContextNoise(event)) return 'system'
  if (type === 'tool.error' || type === 'task.failed' || event?.payload?.error) return 'error'
  if (type === 'user.message' || type === 'assistant.message') return 'message'
  if (type.startsWith('file.') || type === 'artifact.created') return 'file'
  if (type.startsWith('tool.') || type === 'command.exec' || type === 'mcp.call') return 'tool'
  if (type === 'usage.recorded') return 'usage'
  return 'system'
}

function isToolRelated(event: any): boolean {
  const category = eventCategory(event)
  return category === 'tool' || category === 'error' || category === 'file'
}

function explicitDurationMs(value: any, depth = 0): number | null {
  if (!value || typeof value !== 'object' || depth > 7) return null
  if (typeof value.duration_ms === 'number') return value.duration_ms
  if (typeof value.durationMs === 'number') return value.durationMs
  if (value.duration && typeof value.duration === 'object') {
    const secs = Number(value.duration.secs)
    const nanos = Number(value.duration.nanos)
    if (Number.isFinite(secs) || Number.isFinite(nanos)) {
      return (Number.isFinite(secs) ? secs * 1000 : 0) + (Number.isFinite(nanos) ? nanos / 1_000_000 : 0)
    }
  }
  for (const item of Object.values(value)) {
    if (item && typeof item === 'object') {
      const found = explicitDurationMs(item, depth + 1)
      if (found !== null) return found
    }
  }
  return null
}

function eventRange(event: any): { start: number; end: number } {
  const timestamp = timeMs(event)
  const estimated = typeof event.__estimatedDurationMs === 'number' ? event.__estimatedDurationMs : null
  const duration = explicitDurationMs(event.payload) ?? estimated
  if (duration !== null && duration >= 0 && timestamp) {
    return { start: Math.max(0, timestamp - duration), end: timestamp }
  }
  return { start: timestamp, end: timestamp }
}

function makeSpan(event: any, children: any[]): Span {
  const all = [event, ...children]
  const ranges = all.map(eventRange)
  const start = Math.min(...ranges.map((item) => item.start))
  const end = Math.max(...ranges.map((item) => item.end))
  const category = eventCategory(event)
  return {
    key: event.id || `${event.timestamp}-${event.sequence_no}`,
    event,
    children,
    start,
    end,
    category,
    hasError: all.some((item) => eventCategory(item) === 'error'),
  }
}

function exactEventKey(event: any): string {
  const content = String(event.content_text ?? '')
  const isMessage = event.event_type === 'user.message' || event.event_type === 'assistant.message'
  return [
    event.event_type ?? '',
    event.actor ?? '',
    event.tool_name ?? '',
    event.tool_call_id ?? '',
    isMessage ? '' : event.timestamp ?? '',
    content.length,
    content.slice(0, 240),
    content.slice(-120),
  ].join('|')
}

function withEstimatedDurations(events: any[]): any[] {
  const annotated = events.map((event) => ({ ...event }))
  annotated.forEach((event, index) => {
    if (index === 0) return
    const category = eventCategory(event)
    if (event.event_type !== 'assistant.message' && category !== 'tool' && category !== 'file') return
    if (explicitDurationMs(event.payload) !== null) return
    const gap = timeMs(event) - timeMs(annotated[index - 1])
    const cap = event.event_type === 'assistant.message' ? 10 * 60_000 : 30 * 60_000
    if (gap > 0) event.__estimatedDurationMs = Math.min(gap, cap)
  })
  return annotated
}

function buildSpans(events: any[]): Span[] {
  const seenExact = new Set<string>()
  const sorted = withEstimatedDurations([...events].sort(compareEvents)).filter((event) => {
    const key = exactEventKey(event)
    if (seenExact.has(key)) return false
    seenExact.add(key)
    return true
  })
  const groups = new Map<string, any[]>()
  for (const event of sorted) {
    if (!event.tool_call_id || !isToolRelated(event)) continue
    const key = String(event.tool_call_id)
    groups.set(key, [...(groups.get(key) ?? []), event])
  }
  const groupedKeys = new Set([...groups.entries()].filter(([, items]) => items.length > 1).map(([key]) => key))
  const emitted = new Set<string>()
  const spans: Span[] = []
  const primaryPriority = ['tool.call', 'command.exec', 'file.write', 'file.read', 'file.delete', 'mcp.call', 'tool.error', 'tool.result']
  for (const event of sorted) {
    const groupKey = event.tool_call_id ? String(event.tool_call_id) : ''
    if (!groupKey || !groupedKeys.has(groupKey)) {
      spans.push(makeSpan(event, []))
      continue
    }
    if (emitted.has(groupKey)) continue
    emitted.add(groupKey)
    const group = [...(groups.get(groupKey) ?? [])].sort(compareEvents)
    const primary = primaryPriority.map((type) => group.find((item) => item.event_type === type)).find(Boolean) ?? group[0]
    const children = group.filter((item) => item.id !== primary.id)
    spans.push(makeSpan(primary, children))
  }
  return spans.sort((a, b) => a.start - b.start)
}

function compressGapMs(gap: number): number {
  if (gap <= 2_000) return gap
  return Math.min(5_000, 1_000 + Math.log10(Math.max(1, gap / 1_000)) * 1_000)
}

function createTimelineScale(spans: Span[], compressed: boolean): TimelineScale {
  const starts = spans.map((span) => span.start).filter(Boolean)
  const ends = spans.map((span) => span.end).filter(Boolean)
  const start = starts.length ? Math.min(...starts) : 0
  const end = ends.length ? Math.max(...ends) : start + 1
  const linearDuration = Math.max(1, end - start)
  const linear: TimelineScale = {
    start,
    end,
    duration: linearDuration,
    map: (ms) => Math.max(0, ms - start),
  }
  if (!compressed) return linear

  const intervals = spans
    .filter((span) => span.end > span.start)
    .map((span) => ({ start: Math.max(start, span.start), end: Math.min(end, span.end) }))
    .sort((a, b) => a.start - b.start)
  if (!intervals.length) return linear
  const merged: Array<{ start: number; end: number }> = []
  for (const interval of intervals) {
    const last = merged[merged.length - 1]
    if (!last || interval.start > last.end + 500) merged.push({ ...interval })
    else last.end = Math.max(last.end, interval.end)
  }

  const mapCompressed = (ms: number): number => {
    let compressedCursor = 0
    let realCursor = start
    for (const segment of merged) {
      if (ms <= segment.start) {
        return compressedCursor + compressGapMs(Math.max(0, ms - realCursor))
      }
      compressedCursor += compressGapMs(Math.max(0, segment.start - realCursor))
      if (ms <= segment.end) {
        return compressedCursor + Math.max(0, ms - segment.start)
      }
      compressedCursor += segment.end - segment.start
      realCursor = segment.end
    }
    return compressedCursor + compressGapMs(Math.max(0, ms - realCursor))
  }
  const duration = Math.max(1, mapCompressed(end))
  return { start, end, duration, map: mapCompressed }
}

function cleanPreview(text: string, limit = 180): string {
  const compact = text.replace(/\s+/g, ' ').trim()
  return compact.length > limit ? `${compact.slice(0, limit)}…` : compact
}

function truncate(text: string, limit: number): string {
  return text.length > limit ? `${text.slice(0, limit)}\n\n… 已截断，原始内容过长 …` : text
}

function payloadText(payload: any): string {
  try {
    return truncate(JSON.stringify(hideInternalReasoning(payload ?? {}), null, 2), 12000)
  } catch {
    return '[payload 无法序列化]'
  }
}

function formatTime(ms: number): string {
  if (!ms) return '—'
  return new Date(ms).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function formatDateTime(value: string | undefined): string {
  if (!value) return '—'
  const ms = Date.parse(value)
  if (Number.isNaN(ms)) return value
  return new Date(ms).toLocaleString('zh-CN', { hour12: false })
}

function formatDuration(ms: number): string {
  if (!ms) return '瞬时'
  if (ms < 1000) return `${Math.max(1, Math.round(ms))}ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}s`
  const minutes = Math.floor(ms / 60_000)
  const seconds = Math.round((ms % 60_000) / 1000)
  return `${minutes}m ${seconds}s`
}

function formatNumber(value: any): string {
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  return new Intl.NumberFormat('zh-CN').format(number)
}

function eventTitle(event: any): string {
  if (event.tool_name) return String(event.tool_name)
  return typeLabels[event.event_type] ?? event.event_type ?? '事件'
}

function matchesQuery(span: Span, query: string): boolean {
  if (!query) return true
  const haystack = [span.event, ...span.children]
    .map((event) => `${event.event_type ?? ''} ${event.actor ?? ''} ${event.tool_name ?? ''} ${event.content_text ?? ''}`)
    .join('\n')
    .toLowerCase()
  return haystack.includes(query.toLowerCase())
}

function filterSpan(span: Span, filter: Filter): boolean {
  if (filter === 'all') return true
  if (filter === 'focused') return span.category !== 'usage' && span.category !== 'system'
  if (filter === 'messages') return span.category === 'message'
  if (filter === 'tools') return span.category === 'tool' || span.category === 'error'
  if (filter === 'files') return span.category === 'file'
  if (filter === 'errors') return span.hasError
  return true
}

interface CanvasTargetChoice {
  collect: (item: CanvasHandoffItem) => void
  items: CanvasHandoffItem[]
  target_mode: 'current' | 'new' | 'existing'
  target_canvas_id?: string
}

async function addEventToCanvas(
  event: any,
  range?: { start: number; end: number; slice: string },
  taskId?: string,
  target?: CanvasTargetChoice,
  projectId?: string,
) {
  const sessionId = event?.session_id
  const eventId = event?.id
  if (!sessionId || !eventId) return
  const targetMeta = {
    target_mode: target?.target_mode ?? 'current',
    target_canvas_id: target?.target_canvas_id,
    project_id: projectId,
  }
  if (range) {
    const slice = range.slice
    if (!slice.trim()) return
    const hash = await sha256Hex(range.slice)
    target?.collect({
      kind: 'excerpt',
      task_id: taskId,
      session_id: sessionId,
      event_ids: [eventId],
      ranges: { [eventId]: { start: range.start, end: range.end, hash } },
      label: `选段：${slice.replace(/\s+/g, ' ').slice(0, 24)}`,
      ...targetMeta,
    })
  } else {
    target?.collect({
      kind: 'excerpt',
      task_id: taskId,
      session_id: sessionId,
      event_ids: [eventId],
      label: `${typeLabels[event.event_type] ?? event.event_type ?? '事件'} · ${String(event.content_text ?? '').slice(0, 32)}`,
      ...targetMeta,
    })
  }
}

function EventDetail({ event, highlight, taskId, canvasTarget, projectId }: { event: any; highlight?: boolean; taskId?: string; canvasTarget?: CanvasTargetChoice; projectId?: string }) {
  const content = String(event.content_text ?? '').trim()
  const contentRef = useRef<HTMLPreElement>(null)
  const mouseUpCleanupRef = useRef<(() => void) | null>(null)
  const [selection, setSelection] = useState<{ start: number; end: number; slice: string; text: string } | null>(null)
  const picked = canvasTarget?.items.some((item) => item.event_ids?.[0] === event.id && !item.ranges)
  const canAdd = Boolean(event?.id && event?.session_id)

  function captureSelection() {
    const pre = contentRef.current
    const sel = window.getSelection()
    if (!pre || !sel || sel.isCollapsed || sel.rangeCount === 0) {
      setSelection(null)
      return
    }
    const range = sel.getRangeAt(0)
    if (!pre.contains(range.commonAncestorContainer)) {
      setSelection(null)
      return
    }
    const preRange = document.createRange()
    preRange.selectNodeContents(pre)
    preRange.setEnd(range.startContainer, range.startOffset)
    const domStart = preRange.toString().length
    const domEnd = domStart + range.toString().length
    // The <pre> renders trimmed content (possibly truncated); map DOM offsets
    // back onto the raw content_text stored by the backend.
    const raw = String(event.content_text ?? '')
    const display = raw.trim()
    const base = display ? raw.indexOf(display) : 0
    const realLen = Math.min(display.length, 8000)
    const start = Math.max(0, Math.min(base + domStart, base + realLen))
    const end = Math.max(start, Math.min(base + domEnd, base + realLen))
    const converted = utf16RangeToCodePointRange(raw, start, end)
    setSelection(converted.slice.trim() ? { ...converted, text: sel.toString() } : null)
  }

  useEffect(() => () => mouseUpCleanupRef.current?.(), [])

  return (
    <div className={`event-detail ${highlight ? 'event-highlight' : ''}`}>
      <div className="event-detail-meta">
        <span>{typeLabels[event.event_type] ?? event.event_type}</span>
        <span>{event.actor ?? 'unknown'}</span>
        {event.tool_name && <span>{event.tool_name}</span>}
        {event.model && <span>{event.model}</span>}
        <span>{formatTime(timeMs(event))}</span>
        {canAdd && (
          <button className="secondary event-add-btn" onClick={() => void addEventToCanvas(event, undefined, taskId, canvasTarget, projectId)} aria-pressed={picked}>{picked ? '已选整条 ✓' : '选这条'}</button>
        )}
      </div>
      {content ? (
        <pre
          ref={contentRef}
          className="event-content"
          onMouseDown={() => {
            mouseUpCleanupRef.current?.()
            window.addEventListener('mouseup', captureSelection, { once: true })
            mouseUpCleanupRef.current = () => window.removeEventListener('mouseup', captureSelection)
          }}
          onKeyUp={captureSelection}
        >{truncate(content, 8000)}</pre>
      ) : (
        <div className="muted">无提取文本，展开 Payload 查看结构化数据。</div>
      )}
      {selection && canAdd && (
        <button
          className="secondary event-add-btn"
          onClick={() => void addEventToCanvas(event, { start: selection.start, end: selection.end, slice: selection.slice }, taskId, canvasTarget, projectId)}
        >
          选取片段（{selection.text.replace(/\s+/g, ' ').slice(0, 30)}…）
        </button>
      )}
      <details className="payload-details">
        <summary>Payload JSON</summary>
        <pre>{payloadText(event.payload)}</pre>
      </details>
    </div>
  )
}

function SpanRow({ span, scale, highlightIds, taskId, canvasTarget, projectId }: { span: Span; scale: TimelineScale; highlightIds?: Set<string>; taskId?: string; canvasTarget?: CanvasTargetChoice; projectId?: string }) {
  const [expanded, setExpanded] = useState(false)
  const rowRef = useRef<HTMLDivElement>(null)
  const highlighted = Boolean(highlightIds?.has(String(span.event.id ?? '')) || span.children.some((child) => highlightIds?.has(String(child.id ?? ''))))
  useEffect(() => {
    if (highlighted) rowRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [highlighted])
  const duration = Math.max(0, span.end - span.start)
  const scaledStart = scale.map(span.start)
  const scaledEnd = scale.map(span.end)
  const left = scale.duration > 0 ? Math.max(0, Math.min(100, (scaledStart / scale.duration) * 100)) : 0
  const scaledWidth = scale.duration > 0 ? ((scaledEnd - scaledStart) / scale.duration) * 100 : 0
  const emphasisWidth = duration <= 0 ? 0.8 : Math.min(16, 1.5 + Math.log10(duration + 10) * 3.2)
  const width = Math.max(scaledWidth, Math.min(emphasisWidth, Math.max(0.8, 100 - left)))
  const preview = cleanPreview(String(span.event.content_text ?? ''))
  const classes = [`span-row`, `span-${span.category}`, span.hasError ? 'has-error' : '', expanded ? 'expanded' : '', highlighted ? 'span-highlight' : ''].filter(Boolean).join(' ')
  return (
    <div className={classes} ref={rowRef}>
      <button className="span-row-button" onClick={() => setExpanded((value) => !value)}>
        <div className="span-identity">
          <span className={span.children.length ? 'span-chevron' : 'span-chevron no-children'}>{expanded ? '▾' : '▸'}</span>
          <span className="span-kind">{categoryNames[span.category]}</span>
          <div className="span-text">
            <div className="span-title-line">
              <strong>{eventTitle(span.event)}</strong>
              {span.event.tool_name && <span>{typeLabels[span.event.event_type] ?? span.event.event_type}</span>}
              <span>{span.event.actor ?? 'unknown'}</span>
              <span>{formatTime(span.start)}</span>
              {span.children.length > 0 && <em>{span.children.length + 1} events</em>}
            </div>
            <div className="span-preview">{preview || '无文本预览'}</div>
          </div>
        </div>
        <div className="span-track" title={`${formatTime(span.start)} · ${formatDuration(duration)}`}>
          <span className="span-bar" style={{ left: `${left}%`, width: `${width}%` }} />
        </div>
        <div className="span-duration">{formatDuration(duration)}</div>
      </button>
      {!expanded && span.children.length > 0 && (
        <div className="child-span-lines">
          {span.children.slice(0, 3).map((child) => (
            <div className="child-span-line" key={child.id}>
              <span className="child-connector" />
              <span className="child-type">{typeLabels[child.event_type] ?? child.event_type}</span>
              <span className="child-preview">{cleanPreview(String(child.content_text ?? ''), 110) || '无文本预览'}</span>
              <span className="child-time">{formatTime(timeMs(child))}</span>
            </div>
          ))}
          {span.children.length > 3 && <div className="child-more">还有 {span.children.length - 3} 个子 span，展开查看</div>}
        </div>
      )}
      {expanded && (
        <div className="span-expanded">
          <EventDetail event={span.event} highlight={highlightIds?.has(String(span.event.id ?? ''))} taskId={taskId} canvasTarget={canvasTarget} projectId={projectId} />
          {span.children.length > 0 && (
            <div className="child-events">
              {span.children.map((child) => <EventDetail key={child.id} event={child} highlight={highlightIds?.has(String(child.id ?? ''))} taskId={taskId} canvasTarget={canvasTarget} projectId={projectId} />)}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="trace-metric">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}

export function SessionTrace({ items, setItems, session, events, usage, highlightEventIds, taskId }: { items: CanvasHandoffItem[]; setItems: React.Dispatch<React.SetStateAction<CanvasHandoffItem[]>>; session: any; events: any[]; usage?: any; highlightEventIds?: string[]; taskId?: string }) {
  const [filter, setFilter] = useState<Filter>('focused')
  const [query, setQuery] = useState('')
  const [limit, setLimit] = useState(200)
  const [compactTimeline, setCompactTimeline] = useState(true)
  const [targetCanvasId, setTargetCanvasId] = useState('')
  const [recentCanvases, setRecentCanvases] = useState<any[]>([])
  const [tip, setTip] = useState('')
  useEffect(() => {
    let active = true
    const last = sessionStorage.getItem(LAST_CANVAS)
    api.canvasesPage({ project_id: session?.project_id || undefined, limit: 100 })
      .then((res) => {
        if (!active) return
        const rows = (res?.items ?? []).filter((row: any) => (row.project_id || '') === (session.project_id || ''))
        setRecentCanvases(rows)
        if (last && rows.some((c: any) => c.id === last)) setTargetCanvasId(last)
      })
      .catch(() => { if (active) setTip('画布列表加载失败，仍可新建画布') })
    return () => { active = false }
  }, [session?.project_id])

  const canvasTarget: CanvasTargetChoice = {
    items, target_mode: targetCanvasId ? 'existing' : 'new', target_canvas_id: targetCanvasId || undefined,
    collect(item) {
      const key = (x: CanvasHandoffItem) => JSON.stringify([x.event_ids, x.ranges])
      setItems((list) => {
        if (list.some((x) => key(x) === key(item))) return list.filter((x) => key(x) !== key(item))
        const rest = list.filter((x) => x.event_ids?.[0] !== item.event_ids?.[0] || (x.ranges && item.ranges))
        return [...rest, item]
      })
    },
  }
  const spans = useMemo(() => buildSpans(events ?? []), [events])
  const filtered = useMemo(
    () => spans.filter((span) => filterSpan(span, filter) && matchesQuery(span, query)),
    [spans, filter, query],
  )
  const visible = filtered.slice(0, limit)
  const eventStarts = spans.map((span) => span.start).filter(Boolean)
  const eventEnds = spans.map((span) => span.end).filter(Boolean)
  const start = eventStarts.length ? Math.min(...eventStarts) : Date.parse(session?.started_at ?? '') || 0
  const end = eventEnds.length ? Math.max(...eventEnds) : Date.parse(session?.updated_at ?? '') || start + 1
  const safeStart = Number.isFinite(start) ? start : 0
  const safeEnd = end > safeStart ? end : safeStart + 1
  const range = { start: safeStart, duration: safeEnd - safeStart }
  const timelineScale = useMemo(() => createTimelineScale(spans, compactTimeline), [spans, compactTimeline])
  const toolCount = spans.filter((span) => span.category === 'tool').length
  const errorCount = spans.filter((span) => span.hasError).length
  const fileCount = spans.filter((span) => span.category === 'file').length
  const models = [...new Set((events ?? []).map((event) => event.model).filter(Boolean))].slice(0, 3)
  const hiddenCount = spans.length - filtered.length
  const highlightIds = useMemo(() => new Set((highlightEventIds ?? []).map(String)), [highlightEventIds])

  function addSessionToCanvas() {
    if (!session?.id) return
    const selected: CanvasHandoffItem[] = items.length ? items : [{
      kind: 'session', task_id: taskId || session?.task_ids?.[0],
      project_id: session?.project_id, session_id: session.id, label: session.title || session.id,
    }]
    queueCanvasItems(selected.map((item) => ({
      ...item, target_mode: canvasTarget.target_mode, target_canvas_id: canvasTarget.target_canvas_id,
    })))
    navigateTo('Canvas')
  }

  return (
    <div className="session-trace">
      <div className="session-hero">
        <div className="session-hero-main">
          <div className="session-eyebrow">
            <ProviderBadge value={session?.provider ?? 'agent'} />
            {session?.surface && <span>{session.surface}</span>}
            {models.map((model) => <span key={model}>{model}</span>)}
          </div>
          <h2>{session?.title || '未命名 Session'}</h2>
          {session?.cwd && <div className="session-path">{session.cwd}</div>}
        </div>
        <div className="session-hero-side">
          <div className={`session-status status-${session?.status ?? 'unknown'}`}>{session?.status ?? 'unknown'}</div>
        </div>
      </div>
      {session?.id && <div className="pick-bar">
        <div className="flow-actions">
          <select aria-label="目标画布" value={targetCanvasId} onChange={(e) => setTargetCanvasId(e.target.value)}>
            <option value="">新建独立画布</option>
            {recentCanvases.map((c) => <option key={c.id} value={c.id}>{c.title}{c.id === sessionStorage.getItem(LAST_CANVAS) ? ' · 上次打开' : ''}</option>)}
          </select>
          <button disabled={items.length > 50} onClick={addSessionToCanvas}>{items.length ? '加入所选 ' + items.length + ' 项' : '加入整个会话'} →</button>
          {!!items.length && <button className="secondary" onClick={() => setItems([])}>清空</button>}
        </div>
        <small role="status">{tip || (items.length > 50 ? '一次最多加入 50 项，请减少选择' : items.length ? '再次点击可取消选择。整条和片段互相替换。' : '展开事件可多选，拖选文字可只取一段。')}</small>
        {!!items.length && <details><summary>检查已选内容</summary>{items.map((item, index) =>
          <button className="secondary" key={index} onClick={() => canvasTarget.collect(item)}>{item.label} ×</button>)}</details>}
      </div>}

      <div className="trace-metrics">
        <Metric label="执行片段" value={spans.length} />
        <Metric label="工具" value={toolCount} />
        <Metric label="文件" value={fileCount} />
        <Metric label="错误" value={errorCount} />
        <Metric label="Tokens" value={formatNumber(usage?.total_tokens)} />
        <Metric label="耗时" value={formatDuration(range.duration)} />
      </div>

      <div className="trace-meta-row">
        <span>开始 {formatDateTime(session?.started_at)}</span>
        <span>更新 {formatDateTime(session?.updated_at)}</span>
        {hiddenCount > 0 && <span>{hiddenCount} 个系统/用量 span 被当前过滤器隐藏</span>}
      </div>

      <div className="trace-toolbar">
        <div className="trace-filters">
          {filterLabels.map((item) => (
            <button key={item.id} className={filter === item.id ? 'active' : ''} onClick={() => { setFilter(item.id); setLimit(200) }}>
              {item.label}
            </button>
          ))}
        </div>
        <input placeholder="搜索当前会话的片段、工具或内容" value={query} onChange={(event) => { setQuery(event.target.value); setLimit(200) }} />
        <label className="compact-toggle"><input type="checkbox" checked={compactTimeline} onChange={(event) => setCompactTimeline(event.target.checked)} />压缩空闲</label>
      </div>

      <div className="trace-header-row">
        <span>执行片段</span>
        <span>时间线</span>
        <span>耗时</span>
      </div>
      <div className="trace-list">
        {visible.map((span) => <SpanRow key={span.key} span={span} scale={timelineScale} highlightIds={highlightIds} taskId={taskId || session?.task_ids?.[0]} canvasTarget={canvasTarget} projectId={session?.project_id || undefined} />)}
        {!visible.length && <div className="empty">当前过滤条件下没有可显示的 span。</div>}
      </div>
      {filtered.length > visible.length && (
        <button className="load-more" onClick={() => setLimit((value) => value + 200)}>
          加载更多 span（{visible.length} / {filtered.length}）
        </button>
      )}
    </div>
  )
}
