import { HarnessButton, memoryMessage } from '../components/Harness'
import { useEffect, useMemo, useRef, useState } from 'react'
import { MEMORY_RUN as RUN_STORAGE_KEY } from '../utils/canvasHandoff'
import { navigateTo } from '../navigation'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'
import { formatDateTime, formatNumber } from '../utils'

const kinds = ['preference', 'fact', 'decision', 'constraint', 'progress', 'failure', 'procedure']
const states = ['candidate', 'confirmed', 'rejected', 'superseded', 'expired', 'archived']


function eventLabel(event: any): string {
  const time = event.timestamp ? String(event.timestamp).slice(11, 19) : ''
  const preview = String(event.content_text ?? event.event_type ?? '').replace(/\s+/g, ' ').slice(0, 40)
  return `${event.event_type ?? 'event'} · ${time} · ${preview}`
}

export function Memories() {
  const [extractTaskId, setExtractTaskId] = useState('')
  const [extract, setExtract] = useState(false)
  const [omitted, setOmitted] = useState<Set<number>>(new Set())
  const [projects, setProjects] = useState<any[]>([])
  const [tasks, setTasks] = useState<any[]>([])
  const [projectId, setProjectId] = useState('')
  const [taskId, setTaskId] = useState('')
  const [kind, setKind] = useState('')
  const [state, setState] = useState('')
  const [query, setQuery] = useState('')
  const [items, setItems] = useState<any[]>([])
  const [selected, setSelected] = useState<any>()
  const [draft, setDraft] = useState('')
  const [appliesWhen, setAppliesWhen] = useState('')
  const [futureEffect, setFutureEffect] = useState('')
  const [rationale, setRationale] = useState('')
  const [memoryTags, setMemoryTags] = useState<any[]>([])
  const [scope, setScope] = useState('task')
  const [expiresAt, setExpiresAt] = useState('')
  const [runStatus, setRunStatus] = useState('')
  const [useRemoteMemory, setUseRemoteMemory] = useState(false)
  const [error, setError] = useState('')
  const [checkedSessions, setCheckedSessions] = useState<Set<string>>(new Set())
  const [sessionEvents, setSessionEvents] = useState<Record<string, any[]>>({})
  const [ranges, setRanges] = useState<Record<string, { start?: string; end?: string }>>({})
  const [estimate, setEstimate] = useState<any>()
  const [sourceDrift, setSourceDrift] = useState<{ message: string; previewCount?: number; currentCount?: number } | null>(null)
  const [estimating, setEstimating] = useState(false)
  const [activeRun, setActiveRun] = useState<any>()
  const [submitting, setSubmitting] = useState(false)

  const refreshId = useRef(0)
  const tagQuery = useRef(0)
  const task = useMemo(() => tasks.find((item) => item.id === extractTaskId), [tasks, extractTaskId])
  const taskSessions: any[] = task?.sessions ?? []

  async function refresh() {
    const params: Record<string, string | undefined> = {
      project_id: projectId || undefined,
      task_id: taskId || undefined,
      kind: kind || undefined,
      state: state || undefined,
      query: query || undefined,
    }
    const version = ++refreshId.current
    const result = await api.memories(params)
    if (version !== refreshId.current) return
    setItems(result.items ?? [])
    if (selected) {
        const next = (result.items ?? []).find((item: any) => item.id === selected.id)
        if (!next) setSelected(undefined)
    }
  }

  useEffect(() => {
    api.projects().then(setProjects).catch(console.error)
    api.tasks().then(setTasks).catch(console.error)
    try {
      const raw = localStorage.getItem(RUN_STORAGE_KEY)
      if (!raw) return
      const ref = JSON.parse(raw)
      if (ref?.run_id) {
        api.memoryRun(ref.run_id).then((run) => {
          if (run) {
            setActiveRun(run)
            if (['queued', 'running'].includes(run.status)) setExtractTaskId((current) => current || ref.task_id || '')
          } else {
            localStorage.removeItem(RUN_STORAGE_KEY)
          }
        }).catch(() => localStorage.removeItem(RUN_STORAGE_KEY))
      }
    } catch {
      localStorage.removeItem(RUN_STORAGE_KEY)
    }
  }, [])

  useEffect(() => { refresh().catch((err) => setError(String(err))) }, [projectId, taskId, kind, state])

  useEffect(() => {
    setCheckedSessions(new Set(taskSessions.map((session) => session.id)))
    setSessionEvents({})
    setRanges({})
    invalidateEstimate()
    setRunStatus('')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [extractTaskId, tasks])

  function selectMemory(item: any) {
    setSelected(item)
    setDraft(item.content ?? '')
    setAppliesWhen(item.applies_when ?? '')
    setFutureEffect(item.future_effect ?? '')
    setRationale(item.rationale ?? '')
    setScope(item.scope ?? 'task')
    setExpiresAt(item.expires_at ? String(item.expires_at).slice(0, 10) : '')
    const version = ++tagQuery.current
    setMemoryTags([])
    api.objectTags('memory', item.id).then((tags) => {
      if (version === tagQuery.current) setMemoryTags(tags)
    }).catch(() => {})
  }

  async function suggestTagsForMemory() {
    if (!selected) return
    const res = await api.suggestTags({ object_type: 'memory', object_id: selected.id, object_version: String(selected.current_revision), mode: 'local' })
    setMemoryTags(res.bindings ?? [])
  }

  async function reviewMemoryTag(bindingId: string, action: 'confirm' | 'reject') {
    if (!selected) return
    await api.reviewTag({ action, binding_id: bindingId })
    setMemoryTags(await api.objectTags('memory', selected.id))
  }

  async function addManualTag() {
    if (!selected) return
    const name = prompt('输入标签名称（例如：选择检索方案）')
    if (!name || !name.trim()) return
    const dim = (prompt('维度（purpose / topic / tool）', 'purpose') || 'purpose').trim()
    await api.reviewTag({
      action: 'add_manual',
      object_type: 'memory',
      object_id: selected.id,
      object_version: String(selected.current_revision),
      dimension: dim,
      display_name: name.trim(),
    })
    setMemoryTags(await api.objectTags('memory', selected.id))
  }

  async function review(action: string, relatedIds: string[] = []) {
    if (!selected) return
    await api.reviewMemory(selected.id, {
      action,
      expected_revision: selected.current_revision,
      related_ids: relatedIds,
      reason: '桌面人工复核',
    })
    await refresh()
    const next = await api.memory(selected.id)
    selectMemory(next)
  }

  async function saveRevision() {
    if (!selected || !draft.trim()) return
    await api.patchMemory(selected.id, {
      content: draft,
      applies_when: appliesWhen || null,
      future_effect: futureEffect || null,
      rationale: rationale || null,
      scope,
      expires_at: expiresAt || null,
    })
    await refresh()
    const next = await api.memory(selected.id)
    selectMemory(next)
  }

  function toggleSession(sessionId: string) {
    setCheckedSessions((current) => {
      const next = new Set(current)
      if (next.has(sessionId)) next.delete(sessionId)
      else next.add(sessionId)
      return next
    })
    invalidateEstimate()
  }

  async function ensureSessionEvents(sessionId: string) {
    if (sessionEvents[sessionId]) return
    try {
      const page = await api.sessionEvents(sessionId, { limit: 1000 })
      setSessionEvents((current) => ({ ...current, [sessionId]: page.items ?? [] }))
    } catch {
      setSessionEvents((current) => ({ ...current, [sessionId]: [] }))
    }
  }

  function setRange(sessionId: string, patch: { start?: string; end?: string }) {
    setRanges((current) => ({ ...current, [sessionId]: { ...(current[sessionId] ?? {}), ...patch } }))
    invalidateEstimate()
  }

  function buildSelections() {
    return [...checkedSessions].map((sessionId) => {
      const range = ranges[sessionId] ?? {}
      const selection: Record<string, unknown> = { session_id: sessionId }
      if (range.start) selection.start_event_id = range.start
      if (range.end) selection.end_event_id = range.end
      return selection
    })
  }

  function createRequestId() {
    return typeof crypto !== 'undefined' && crypto.randomUUID
      ? `ui-${crypto.randomUUID()}`
      : `ui-${taskId}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  }

  const estimateVersion = useRef(0)
  function invalidateEstimate() {
    estimateVersion.current += 1
    setEstimating(false)
    setEstimate(undefined)
    setSourceDrift(null)
  }

  async function previewEstimate() {
    if (!extractTaskId) return alert('请先选择任务')
    const selections = buildSelections()
    if (!selections.length) return alert('请至少勾选一个会话')
    invalidateEstimate()
    const version = estimateVersion.current
    setEstimating(true)
    try {
      const result = await api.estimateMemoryRun({ task_id: extractTaskId, selections, mode: useRemoteMemory ? 'remote' : 'local' })
      if (version === estimateVersion.current) setEstimate(result)
    } catch (err) {
      if (version === estimateVersion.current) setEstimate({ error: String(err) })
    } finally {
      if (version === estimateVersion.current) setEstimating(false)
    }
  }

  function parseApiError(err: unknown): { code?: string; message?: string; details?: any } | null {
    try {
      const parsed = JSON.parse(err instanceof Error ? err.message : String(err))
      return parsed?.detail ?? parsed
    } catch {
      return null
    }
  }

  async function startExtraction(useConfirmedSelection = false) {
    if (!extractTaskId) return alert('请先选择任务')
    const selections = buildSelections()
    if (!selections.length) return alert('请至少勾选一个会话')
    setSubmitting(true)
    setRunStatus('正在提交…')
    setSourceDrift(null)
    try {
      const body: Record<string, unknown> = {
        task_id: extractTaskId,
        selections,
        mode: useRemoteMemory ? 'remote' : 'local',
        request_id: createRequestId(),
      }
      if (estimate?.selection_id) {
        body.selection_id = estimate.selection_id
        body.selection_hash = estimate.selection_hash
        body.use_confirmed_selection = useConfirmedSelection
      }
      const run = await api.createMemoryRun(body)
      setActiveRun(run)
      setExtract(false)
      localStorage.setItem(RUN_STORAGE_KEY, JSON.stringify({ run_id: run.id, task_id: extractTaskId }))
      invalidateEstimate()
    } catch (err) {
      const parsed = parseApiError(err)
      if (parsed?.code === 'SELECTION_CHANGED' || parsed?.code === 'STALE_SELECTION') {
        invalidateEstimate()
        setRunStatus('提取范围已变更或过期，请重新预览。')
      } else if (parsed?.code === 'SOURCE_CHANGED' && parsed?.details?.can_continue_confirmed) {
        setSourceDrift({
          message: parsed.message || '预览后来源发生变化',
          previewCount: parsed.details.preview_event_count,
          currentCount: parsed.details.current_event_count,
        })
        setRunStatus('')
      } else {
        setRunStatus(`提交失败：${err}`)
      }
    } finally {
      setSubmitting(false)
    }
  }

  async function cancelRun() {
    if (!activeRun) return
    try {
      const run = await api.cancelMemoryRun(activeRun.id)
      setActiveRun(run)
      if (!['queued', 'running'].includes(run.status)) localStorage.removeItem(RUN_STORAGE_KEY)
    } catch (err) {
      setRunStatus(`取消失败：${err}`)
    }
  }

  async function retryRun() {
    if (!activeRun) return
    try {
      const run = await api.retryMemoryRun(activeRun.id)
      setActiveRun(run)
      setExtract(false)
      localStorage.setItem(RUN_STORAGE_KEY, JSON.stringify({ run_id: run.id, task_id: extractTaskId }))
      setRunStatus('已重新排队')
    } catch (err) {
      setRunStatus(`重试失败：${err}`)
    }
  }

  const runActive = Boolean(activeRun && ['queued', 'running'].includes(activeRun.status))

  function runStatusLabel(status: string): string {
    return { succeeded: '完成', partial: '部分完成', failed: '失败', cancelled: '已取消' }[status] ?? status
  }

  useEffect(() => {
    if (!runActive || !activeRun?.id) return
    let disposed = false
    let pending = false
    const timer = setInterval(() => {
      if (pending) return
      pending = true
      api.memoryRun(activeRun.id).then((run) => {
        if (disposed) return
        setActiveRun(run)
        if (['queued', 'running'].includes(run.status)) {
          const progress = run.progress ?? {}
          const batchText = progress.total_batches ? `${progress.batches ?? 0}/${progress.total_batches}` : `${progress.batches ?? 0}`
          setRunStatus(`提取进行中：${run.status}，批次 ${batchText}，候选 ${progress.candidates ?? 0}`)
        } else {
          setExtract(false)
          setRunStatus(`提取${runStatusLabel(run.status)}：候选 ${run.progress?.candidates ?? 0}，新增 ${run.progress?.new_memories ?? 0}${run.error ? `，${run.error}` : ''}`)
          refresh().catch(console.error)
        }
      }).catch((err) => { if (!disposed) setRunStatus(`查询运行状态失败：${err}`) })
        .finally(() => { pending = false })
    }, 1000)
    return () => { disposed = true; clearInterval(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeRun?.id, activeRun?.status, runActive])

  // Only retain indexes for the last result, never the candidate text.
  const selectionKey = RUN_STORAGE_KEY + ':selection'
  useEffect(() => {
    if (!activeRun?.id) return
    if (runActive) sessionStorage.removeItem(selectionKey)
    try {
      const saved = JSON.parse(sessionStorage.getItem(selectionKey) || 'null')
      setOmitted(new Set(saved?.id === activeRun.id ? saved.indexes : []))
    } catch { setOmitted(new Set()) }
  }, [activeRun?.id, runActive])

  function updateSelection(next: Set<number>) {
    setOmitted(next)
    sessionStorage.setItem(selectionKey, JSON.stringify({ id: activeRun.id, indexes: [...next] }))
  }

  const candidates = useMemo(() => (activeRun?.batches ?? []).flatMap((b: any) => b.result?.candidates ?? []), [activeRun])
  const included = candidates.filter((_: any, i: number) => !omitted.has(i))
  const conflicts = useMemo(() => selected?.conflicts ?? [], [selected])
  const mode = useRemoteMemory ? 'remote' : 'local'

  return (
    <div>
      <PageHeader
        eyebrow="Memory Review"
        title="记忆"
        subtitle="从会话提取候选记忆，复核后可长期使用，也可以直接带入本次对话。"
        actions={<button aria-expanded={extract} onClick={() => { if (!extract && !extractTaskId) setExtractTaskId(taskId); setExtract(!extract) }}>{extract ? '收起提取' : '从会话提取'}</button>}
      />
      {(runActive || error || (runStatus && !activeRun)) && <div className="card flow-actions" role="status">
        {error || runStatus || '正在提取记忆…'}
        {runActive && <button className="secondary" onClick={cancelRun}>取消提取</button>}
      </div>}
      {activeRun && !runActive && !extract && <section className="card run-summary">
        <div className="flow-actions">
          <strong>最近提取 · {runStatusLabel(activeRun.status)}</strong>
          <span>{included.length} / {candidates.length} 条已选</span>
          {!!candidates.length && <HarnessButton primary title="提取结果 · 未复核" text={memoryMessage(included)}
            projectId={activeRun.project_id || tasks.find((t) => t.id === activeRun.task_id)?.project_id} />}
          {['failed', 'cancelled', 'partial'].includes(activeRun.status) && <button className="secondary" onClick={retryRun}>重试</button>}
          <button className="secondary" onClick={() => { localStorage.removeItem(RUN_STORAGE_KEY); setActiveRun(null); setRunStatus('') }}>隐藏结果</button>
        </div>
        {activeRun.error && <p role="alert">{activeRun.error}</p>}
        {!!candidates.length && <details><summary>选择要带入的内容 · 不改变记忆状态</summary>
          <div className="flow-actions">
            <button className="secondary" onClick={() => updateSelection(new Set())}>全选</button>
            <button className="secondary" onClick={() => updateSelection(new Set(candidates.map((_: any, i: number) => i)))}>清空选择</button>
          </div>
          {candidates.map((item: any, i: number) => <label key={i} className="check-row">
            <input type="checkbox" checked={!omitted.has(i)} onChange={() => {
              const next = new Set(omitted)
              if (next.has(i)) next.delete(i); else next.add(i)
              updateSelection(next)
            }} />{item.content}
          </label>)}
        </details>}
      </section>}
      {extract && <section className="card extract-panel">
        <div className="flow-actions">
          <strong>从任务会话提取</strong>
          <select aria-label="提取任务" value={extractTaskId} onChange={(e) => setExtractTaskId(e.target.value)}>
            <option value="">选择任务…</option>
            {tasks.map((t) => <option key={t.id} value={t.id}>{t.title}</option>)}
          </select>
          <button className="secondary" onClick={() => navigateTo('History')}>从历史选段 →</button>
        </div>
        {!taskSessions.length && <p className="muted">{extractTaskId ? '这个任务还没有会话。' : '选择任务后可勾选会话。'}没有任务也可以从历史选段，加入画布后提取。</p>}
      {extractTaskId && taskSessions.length > 0 && (
        <div className="card">
          <div className="flow-actions"><strong>已选 {checkedSessions.size} / {taskSessions.length} 个会话</strong>
            <button className="secondary" onClick={() => {
              setCheckedSessions(checkedSessions.size === taskSessions.length ? new Set() : new Set(taskSessions.map((item: any) => item.id)))
              invalidateEstimate()
            }}>{checkedSessions.size === taskSessions.length ? '清空选择' : '全选'}</button>
          </div>
          <div className="source-list">
            {taskSessions.map((session: any) => {
              const checked = checkedSessions.has(session.id)
              const events = sessionEvents[session.id]
              const range = ranges[session.id] ?? {}
              return (
                <div className="source-item" key={session.id} style={{ alignItems: 'flex-start' }}>
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleSession(session.id)}
                    style={{ marginTop: 4 }}
                  />
                  <div className="source-item-main">
                    <strong>{session.title || session.id}</strong>
                    <span>{session.provider || 'agent'} · {session.status || ''}</span>
                    {checked && (
                      <details onToggle={(e) => { if (e.currentTarget.open) void ensureSessionEvents(session.id) }}>
                        <summary>{range.start || range.end ? '已限定事件范围' : '全部事件 · 调整范围'}</summary>
                        {!events && <small>正在加载事件…</small>}
                        <div className="inline-form">
                        <select value={range.start ?? ''} onChange={(event) => setRange(session.id, { start: event.target.value || undefined })}>
                          <option value="">起始事件（默认第一条）</option>
                          {(events ?? []).map((event: any) => <option key={event.id} value={event.id}>{eventLabel(event)}</option>)}
                        </select>
                        <select value={range.end ?? ''} onChange={(event) => setRange(session.id, { end: event.target.value || undefined })}>
                          <option value="">结束事件（默认最后一条）</option>
                          {(events ?? []).map((event: any) => <option key={event.id} value={event.id}>{eventLabel(event)}</option>)}
                        </select>
                        {events && events.length >= 1000 && <span className="muted">仅加载前 1000 条事件</span>}
                        </div>
                      </details>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
          <div className="flow-actions">
            <label className="check-row"><input type="checkbox" checked={useRemoteMemory} onChange={(event) => { setUseRemoteMemory(event.target.checked); invalidateEstimate() }} />远程模型提取</label>
            <button className="secondary" onClick={previewEstimate} disabled={!checkedSessions.size || estimating || runActive}>{estimating ? '正在估算…' : '预览范围与用量'}</button>
            {!useRemoteMemory && <button onClick={() => startExtraction()} disabled={runActive || submitting || !checkedSessions.size}>{submitting ? '正在提交…' : '按本地规则提取'}</button>}
          </div>
        </div>
      )}
      {estimate && !estimate.error && (
        <div className="card">
          <div className="section-heading"><div><h2>提取预估</h2><p>{mode === 'remote' ? '请核对下方将要发送的内容' : '仅本地处理'}</p></div></div>
          <div className="source-list">
            {(estimate.selections ?? []).map((selection: any) => (
              <div className="source-item" key={selection.session_id}>
                <div className="source-item-main">
                  <strong>{selection.session_title || selection.session_id}</strong>
                  <span>{selection.provider || ''} · {selection.event_count} 条事件 · 约 {formatNumber(selection.est_tokens)} tokens</span>
                  {(selection.sample_texts ?? []).map((sample: string, index: number) => (
                    <span key={index} className="row-subtitle">「{sample}」</span>
                  ))}
                </div>
              </div>
            ))}
          </div>
          <p className="muted" style={{ marginTop: 8 }}>
            合计 {estimate.totals?.events ?? 0} 条事件 / {formatNumber(estimate.totals?.est_tokens ?? 0)} tokens（估算）
            {estimate.remote_allowed === false && mode === 'remote' ? ' · 当前项目未授权远程处理' : ''}
          </p>
          {useRemoteMemory && <button onClick={() => startExtraction()} disabled={!estimate.selection_id || estimate.remote_allowed === false || runActive || submitting}>确认范围并发送至远程模型</button>}
        </div>
      )}
      {estimate?.error && <div className="card muted">预估失败：{estimate.error}</div>}
      {sourceDrift && (
        <div className="card">
          <div className="section-heading"><div><h2>来源已变化</h2><p>{sourceDrift.message}</p></div></div>
          <p className="muted">
            预览时 {sourceDrift.previewCount ?? '?'} 条事件，当前 {sourceDrift.currentCount ?? '?'} 条事件。你可以选择按原来确认的范围继续，或重新预览最新内容。
          </p>
          <div className="toolbar" style={{ marginTop: 8 }}>
            <button onClick={() => startExtraction(true)} disabled={submitting}>按原来确认的范围继续</button>
            <button className="secondary" onClick={previewEstimate} disabled={estimating}>重新预览最新内容</button>
          </div>
        </div>
      )}
      </section>}
      <div className="card filter-panel">
        <select value={projectId} onChange={(event) => { setProjectId(event.target.value); setTaskId('') }}>
          <option value="">全部项目</option>
          {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
        <select value={taskId} onChange={(event) => setTaskId(event.target.value)}>
          <option value="">全部任务</option>
          {tasks.filter((t) => !projectId || t.project_id === projectId).map((task) => <option key={task.id} value={task.id}>{task.title}</option>)}
        </select>
        <select value={kind} onChange={(event) => setKind(event.target.value)}>
          <option value="">全部类型</option>
          {kinds.map((item) => <option key={item} value={item}>{item}</option>)}
        </select>
        <select value={state} onChange={(event) => setState(event.target.value)}>
          <option value="">全部状态</option>
          {states.map((item) => <option key={item} value={item}>{item}</option>)}
        </select>
        <input placeholder="搜索主题或内容" value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => event.key === 'Enter' && refresh()} />
        <button className="secondary" onClick={refresh}>刷新</button>
      </div>
      <div className="split memory-split">
        <div className="card list">
          {!items.length && <EmptyState text="暂无匹配的记忆。可调整筛选，或点击「从会话提取」。" />}
          {items.map((item) => (
            <button key={item.id} className={`row clickable ${selected?.id === item.id ? 'selected' : ''}`} onClick={() => selectMemory(item)}>
              <span className={`badge memory-state-${item.state}`}>{item.state}</span>
              <div className="row-main">
                <strong>{item.subject}</strong>
                <span className="row-subtitle">{item.kind} · {item.scope} · r{item.current_revision} · {item.content}</span>
              </div>
              {(item.conflicts ?? []).length > 0 && <span className="badge conflict-badge">冲突</span>}
            </button>
          ))}
        </div>
        <div className="card detail">
          {!selected && <EmptyState text="选择记忆进行复核、修订和冲突裁决。" />}
          {selected && (
            <>
              <div className="toolbar">
                <HarnessButton title={selected.subject || '压缩记忆'} disabled={!draft.trim()}
                  text={memoryMessage([{ content: draft, applies_when: appliesWhen, future_effect: futureEffect, rationale }])}
                  projectId={selected.scope === 'project' ? selected.scope_id : tasks.find((t) => t.id === selected.scope_id)?.project_id} />
                <button onClick={() => review('confirm')} disabled={selected.state === 'confirmed'}>确认</button>
                <button className="secondary" onClick={() => review('reject')}>拒绝</button>
                <button className="secondary" onClick={() => review('archive')}>归档</button>
                <button className="secondary" onClick={() => review('reopen')}>重新复核</button>
              </div>
              <label className="form-label">内容</label>
              <textarea rows={4} value={draft} onChange={(event) => setDraft(event.target.value)} />
              <div className="inline-form">
                <input placeholder="适用条件（如：本项目 / 以后都）" value={appliesWhen} onChange={(event) => setAppliesWhen(event.target.value)} />
                <input placeholder="下次交互如何改变" value={futureEffect} onChange={(event) => setFutureEffect(event.target.value)} />
              </div>
              <input placeholder="必要原因（至多一句，可选）" value={rationale} onChange={(event) => setRationale(event.target.value)} />
              {selected.supersedes_candidate && <div className="muted">可能替代旧结论：{selected.supersedes_candidate}</div>}
              <div className="inline-form">
                <select value={scope} onChange={(event) => setScope(event.target.value)}>
                  <option value="task">task</option>
                  <option value="project">project</option>
                  <option value="global">global</option>
                </select>
                <input type="date" value={expiresAt} onChange={(event) => setExpiresAt(event.target.value)} />
                <button className="secondary" onClick={saveRevision}>保存修订</button>
              </div>
              <section>
                <div className="toolbar">
                  <h3>用途与主题标签</h3>
                  <button className="secondary" onClick={() => void suggestTagsForMemory()}>建议标签</button>
                  <button className="secondary" onClick={() => void addManualTag()}>手动添加</button>
                </div>
                {memoryTags.map((b: any) => (
                  <div className="row" key={b.id}>
                    <div className="row-main">
                      <strong>[{b.dimension}] {b.display_name}</strong>
                      <span className="row-subtitle">{b.status} · {b.source}{b.reason ? ` · ${b.reason}` : ''}</span>
                    </div>
                    {b.status !== 'confirmed' && <button className="secondary" onClick={() => void reviewMemoryTag(b.id, 'confirm')}>确认</button>}
                    {b.status !== 'rejected' && <button className="secondary" onClick={() => void reviewMemoryTag(b.id, 'reject')}>拒绝</button>}
                  </div>
                ))}
                {!memoryTags.length && <p className="muted">暂无标签。</p>}
              </section>
              {conflicts.length > 0 && (
                <section className="conflict-panel">
                  <h3>待处理冲突</h3>
                  {conflicts.map((conflict: any) => (
                    <div className="row" key={conflict.id}>
                      <div className="row-main">
                        <strong>{conflict.other_subject}</strong>
                        <span className="row-subtitle">与 {conflict.to_id === selected.id ? conflict.from_id : conflict.to_id} 冲突</span>
                      </div>
                      <button className="secondary" onClick={() => review('supersede', [conflict.to_id === selected.id ? conflict.from_id : conflict.to_id])}>用当前记忆替代</button>
                      <button className="secondary" onClick={() => review('keep')}>保留当前结论</button>
                    </div>
                  ))}
                </section>
              )}
              <section>
                <h3>证据</h3>
                {(selected.evidence ?? []).map((evidence: any) => (
                  <div className="row evidence-row" key={evidence.id}>
                    <div className="row-main">
                      <strong>{evidence.role} · {evidence.session_id}/{evidence.event_id}</strong>
                      <span className="row-subtitle">{evidence.quote}</span>
                    </div>
                  </div>
                ))}
                {!(selected.evidence ?? []).length && <EmptyState text="没有有效证据；该记忆不会进入自动交接。" />}
              </section>
              <section>
                <h3>版本</h3>
                {(selected.revisions ?? []).map((revision: any) => (
                  <div className="row" key={revision.revision}>
                    <div className="row-main">
                      <strong>r{revision.revision} · {revision.origin}</strong>
                      <span className="row-subtitle">{revision.content}</span>
                    </div>
                    <span className="row-meta">{formatDateTime(revision.created_at)}</span>
                  </div>
                ))}
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
