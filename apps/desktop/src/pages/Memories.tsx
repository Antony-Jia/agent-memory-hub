import { useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'
import { formatDateTime } from '../utils'

const kinds = ['preference', 'fact', 'decision', 'constraint', 'progress', 'failure', 'procedure']
const states = ['candidate', 'confirmed', 'rejected', 'superseded', 'expired', 'archived']

export function Memories() {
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
  const [scope, setScope] = useState('task')
  const [expiresAt, setExpiresAt] = useState('')
  const [runStatus, setRunStatus] = useState('')
  const [useRemoteMemory, setUseRemoteMemory] = useState(false)
  const [error, setError] = useState('')

  async function refresh() {
    const params: Record<string, string | undefined> = {
      project_id: projectId || undefined,
      task_id: taskId || undefined,
      kind: kind || undefined,
      state: state || undefined,
      query: query || undefined,
    }
    const result = await api.memories(params)
    setItems(result.items ?? [])
    if (selected) {
        const next = (result.items ?? []).find((item: any) => item.id === selected.id)
        if (next) selectMemory(next)
    }
  }

  useEffect(() => {
    api.projects().then(setProjects).catch(console.error)
    api.tasks().then(setTasks).catch(console.error)
  }, [])
  useEffect(() => { refresh().catch((err) => setError(String(err))) }, [projectId, taskId, kind, state])

  function selectMemory(item: any) {
    setSelected(item)
    setDraft(item.content ?? '')
    setScope(item.scope ?? 'task')
    setExpiresAt(item.expires_at ? String(item.expires_at).slice(0, 10) : '')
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
      scope,
      expires_at: expiresAt || null,
    })
    await refresh()
    const next = await api.memory(selected.id)
    selectMemory(next)
  }

  async function extractSelectedTask() {
    if (!taskId) return alert('请先选择任务')
    const task = tasks.find((item) => item.id === taskId)
    const selections = (task?.sessions ?? []).map((session: any) => ({ session_id: session.id }))
    if (!selections.length) return alert('该任务没有已确认关联的 Session；请先在 Tasks 页确认候选。')
    setRunStatus('正在提取…')
    let run = await api.createMemoryRun({ task_id: taskId, selections, mode: useRemoteMemory ? 'remote' : 'local', request_id: `ui-${Date.now()}` })
    const deadline = Date.now() + 30000
    while ((run.status === 'queued' || run.status === 'running') && Date.now() < deadline) {
      setRunStatus(`提取进行中：${run.status}，批次 ${run.progress?.batches ?? 0}`)
      await new Promise((resolve) => setTimeout(resolve, 300))
      run = await api.memoryRun(run.id)
    }
    setRunStatus(`提取完成：${run.status}，候选 ${run.progress?.candidates ?? 0}，新增 ${run.progress?.new_memories ?? 0}`)
    await refresh()
  }

  const conflicts = useMemo(() => selected?.conflicts ?? [], [selected])

  return (
    <div>
      <PageHeader
        eyebrow="Memory Review"
        title="记忆复核"
        subtitle="把用户确认过的事实、决定、约束和失败经验沉淀为带证据、可修订、可失效的记忆。"
        actions={<button onClick={extractSelectedTask}>从任务已选会话提取</button>}
      />
      <div className="card filter-panel">
        <select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          <option value="">全部项目</option>
          {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
        <select value={taskId} onChange={(event) => setTaskId(event.target.value)}>
          <option value="">全部任务</option>
          {tasks.map((task) => <option key={task.id} value={task.id}>{task.title}</option>)}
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
        <label className="check-row"><input type="checkbox" checked={useRemoteMemory} onChange={(event) => setUseRemoteMemory(event.target.checked)} /> 本次使用远程提取</label>
        <button className="secondary" onClick={refresh}>刷新</button>
      </div>
      {runStatus && <div className="card muted">{runStatus}</div>}
      {error && <div className="card muted">{error}</div>}
      <div className="split memory-split">
        <div className="card list">
          {!items.length && <EmptyState text="暂无记忆。先在 Tasks 确认关联会话，再运行本地提取。" />}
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
                <button onClick={() => review('confirm')} disabled={selected.state === 'confirmed'}>确认</button>
                <button className="secondary" onClick={() => review('reject')}>拒绝</button>
                <button className="secondary" onClick={() => review('archive')}>归档</button>
                <button className="secondary" onClick={() => review('reopen')}>重新复核</button>
              </div>
              <label className="form-label">内容</label>
              <textarea rows={4} value={draft} onChange={(event) => setDraft(event.target.value)} />
              <div className="inline-form">
                <select value={scope} onChange={(event) => setScope(event.target.value)}>
                  <option value="task">task</option>
                  <option value="project">project</option>
                  <option value="global">global</option>
                </select>
                <input type="date" value={expiresAt} onChange={(event) => setExpiresAt(event.target.value)} />
                <button className="secondary" onClick={saveRevision}>保存修订</button>
              </div>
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
