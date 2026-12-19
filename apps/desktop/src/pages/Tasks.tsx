import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'
import { ProviderBadge, StatusBadge, providerClass } from '../components/ProviderBadge'

export function Tasks() {
  const [tasks, setTasks] = useState<any[]>([])
  const [sessions, setSessions] = useState<any[]>([])
  const [projects, setProjects] = useState<any[]>([])
  const [projectId, setProjectId] = useState('')
  const [title, setTitle] = useState('')
  const [objective, setObjective] = useState('')
  const [selectedTasks, setSelectedTasks] = useState<string[]>([])
  const [selectedSessions, setSelectedSessions] = useState<Record<string, string[]>>({})
  const [linkChoices, setLinkChoices] = useState<Record<string, string>>({})
  const [splitTitles, setSplitTitles] = useState<Record<string, string>>({})
  const [candidates, setCandidates] = useState<Record<string, any[]>>({})
  const [taskTags, setTaskTags] = useState<Record<string, any[]>>({})
  const [searchQuery, setSearchQuery] = useState('')
  const [searchResults, setSearchResults] = useState<any[] | null>(null)
  const [targetAgent, setTargetAgent] = useState('')

  async function refresh() {
    const [taskRows, sessionRows, projectRows] = await Promise.all([api.tasksWithTags(), api.sessions(), api.projects()])
    setTasks(taskRows)
    setSessions(sessionRows)
    setProjects(projectRows)
    setTaskTags(Object.fromEntries(taskRows.map((task: any) => [task.id, task.tags ?? []])))
  }

  async function runObjectSearch() {
    if (!searchQuery.trim()) {
      setSearchResults(null)
      return
    }
    const res = await api.searchObjects({ q: searchQuery.trim(), project_id: projectId || undefined, limit: 20 })
    setSearchResults(res?.items ?? [])
  }

  async function suggestTagsForTask(taskId: string) {
    const res = await api.suggestTags({ object_type: 'task', object_id: taskId, mode: 'local' })
    setTaskTags((cur) => ({ ...cur, [taskId]: res.bindings ?? [] }))
  }

  async function addManualTaskTag(taskId: string) {
    const name = prompt('输入标签名称（例如：排查故障 / 全文检索 / SQLite）')
    if (!name || !name.trim()) return
    const dim = (prompt('维度（purpose / topic / tool）', 'purpose') || 'purpose').trim()
    await api.reviewTag({ action: 'add_manual', object_type: 'task', object_id: taskId, dimension: dim, display_name: name.trim() })
    setTaskTags((cur) => ({ ...cur, [taskId]: cur[taskId] ?? [] }))
    const updated = await api.objectTags('task', taskId)
    setTaskTags((cur) => ({ ...cur, [taskId]: updated }))
  }

  async function reviewTaskTag(taskId: string, bindingId: string, action: 'confirm' | 'reject') {
    await api.reviewTag({ action, binding_id: bindingId })
    const updated = await api.objectTags('task', taskId)
    setTaskTags((cur) => ({ ...cur, [taskId]: updated }))
  }
  useEffect(() => { refresh().catch(console.error) }, [])

  async function create() {
    if (!title.trim()) return
    await api.createTask(title, objective || undefined, projectId || undefined)
    setTitle('')
    setObjective('')
    setProjectId('')
    await refresh()
  }

  async function updateStatus(taskId: string, status: string) {
    await api.updateTaskStatus(taskId, status)
    await refresh()
  }

  async function handoff(taskId: string) {
    await api.createHandoff(taskId, targetAgent || undefined)
    alert('上下文交接包已生成，可在 Handoffs 页面复制。')
  }

  function toggleTask(id: string) {
    setSelectedTasks((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id])
  }

  function toggleSession(taskId: string, sessionId: string) {
    setSelectedSessions((current) => {
      const existing = current[taskId] ?? []
      return { ...current, [taskId]: existing.includes(sessionId) ? existing.filter((item) => item !== sessionId) : [...existing, sessionId] }
    })
  }

  async function link(taskId: string) {
    const sessionId = linkChoices[taskId]
    if (!sessionId) return
    await api.linkSession(taskId, sessionId)
    setLinkChoices({ ...linkChoices, [taskId]: '' })
    await refresh()
  }

  async function loadCandidates(taskId: string) {
    const result = await api.taskCandidates(taskId)
    setCandidates({ ...candidates, [taskId]: result.items ?? [] })
  }

  async function reviewCandidate(taskId: string, sessionId: string, action: 'link' | 'ignore' | 'reset') {
    await api.reviewCandidate(taskId, sessionId, action)
    await refresh()
    await loadCandidates(taskId)
  }

  async function mergeSelected() {
    if (selectedTasks.length < 2) return alert('请先勾选至少两个任务')
    const [target, ...sources] = selectedTasks
    await api.mergeTasks(target, sources)
    setSelectedTasks([])
    await refresh()
  }

  async function split(taskId: string) {
    const ids = selectedSessions[taskId] ?? []
    const newTitle = splitTitles[taskId]?.trim()
    if (!ids.length || !newTitle) return alert('请勾选 Session 并填写新任务标题')
    await api.splitTask(taskId, ids, newTitle)
    setSelectedSessions({ ...selectedSessions, [taskId]: [] })
    setSplitTitles({ ...splitTitles, [taskId]: '' })
    await refresh()
  }

  return (
    <div>
      <PageHeader
        eyebrow="Work Graph"
        title="任务管理"
        subtitle="把分散在不同 Agent 中的 Session 组织成任务，并生成可迁移的上下文交接包。"
      />
      <div className="card filter-panel">
        <input
          placeholder="按用途标签、别名或关键词检索任务与记忆（如：排查故障 / FTS5 / 索引）"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && void runObjectSearch()}
        />
        <button className="secondary" onClick={() => void runObjectSearch()}>检索对象</button>
        {searchResults && <button className="secondary" onClick={() => { setSearchQuery(''); setSearchResults(null) }}>清除</button>}
      </div>
      {searchResults && (
        <div className="card" style={{ marginBottom: 14 }}>
          <strong>检索结果（{searchResults.length} 条 · 零模型调用）</strong>
          {searchResults.map((item) => (
            <div className="row" key={`${item.object_type}-${item.object_id}`}>
              <span className="badge">{item.object_type}</span>
              <div className="row-main">
                <strong>{item.title}</strong>
                <span className="row-subtitle">{item.summary} · 命中：{(item.match_reasons ?? []).join(' / ')}</span>
              </div>
            </div>
          ))}
          {!searchResults.length && <p className="muted">没有匹配的任务或有效记忆。</p>}
        </div>
      )}
      <div className="card filter-panel task-create-panel">
        <input placeholder="任务标题" value={title} onChange={(e) => setTitle(e.target.value)} />
        <input placeholder="任务目标" value={objective} onChange={(e) => setObjective(e.target.value)} />
        <select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          <option value="">项目：未指定</option>
          {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
        <select value={targetAgent} onChange={(event) => setTargetAgent(event.target.value)}>
          <option value="">交接目标：未指定</option>
          <option value="pi">Pi</option>
          <option value="codex">Codex</option>
          <option value="antigravity">Antigravity</option>
        </select>
        <button onClick={create}>创建任务</button>
        <button className="secondary" onClick={mergeSelected}>合并选中任务</button>
      </div>
      {tasks.length === 0 && <EmptyState text="暂无任务。手动创建后可将 Session 关联到任务。" />}
      <div className="task-list">
        {tasks.map((task) => {
          const linkedIds = new Set((task.sessions ?? []).map((session: any) => session.id))
          const available = sessions.filter((session) => !linkedIds.has(session.id))
          return (
            <section className="card task-card" key={task.id}>
              <div className="task-header">
                <label className="task-select">
                  <input type="checkbox" checked={selectedTasks.includes(task.id)} onChange={() => toggleTask(task.id)} />
                  <div className="task-title-copy">
                    <strong>{task.title}</strong>
                    <span>{task.objective || '未填写任务目标'}</span>
                  </div>
                </label>
                <StatusBadge value={task.status} />
                <select className="status-select" value={task.status} onChange={(event) => updateStatus(task.id, event.target.value)}>
                  <option value="active">active</option>
                  <option value="pending">pending</option>
                  <option value="completed">completed</option>
                  <option value="failed">failed</option>
                  <option value="archived">archived</option>
                </select>
              </div>
              <div className="task-body">
                <div className="row">
                  <div className="row-main"><strong>关联 Session</strong><span className="row-subtitle">勾选后可拆分为新任务</span></div>
                  <span className="row-meta">{task.sessions?.length ?? 0} 个</span>
                </div>
                {(task.sessions ?? []).map((session: any) => (
                  <label className={`row session-link-row provider-row ${providerClass(session.provider, 'provider-row')}`} key={session.id}>
                    <input type="checkbox" checked={(selectedSessions[task.id] ?? []).includes(session.id)} onChange={() => toggleSession(task.id, session.id)} />
                    <ProviderBadge value={session.provider} />
                    <div className="row-main">
                      <strong>{session.title || session.source_session_id}</strong>
                      <span className="row-subtitle">{session.surface || 'agent'} · {session.status || 'unknown'}</span>
                    </div>
                  </label>
                ))}
                <div className="task-controls">
                  <select value={linkChoices[task.id] ?? ''} onChange={(event) => setLinkChoices({ ...linkChoices, [task.id]: event.target.value })}>
                    <option value="">选择要关联的 Session</option>
                    {available.map((session) => <option key={session.id} value={session.id}>{session.provider} / {session.title || session.source_session_id}</option>)}
                  </select>
                  <button className="secondary" onClick={() => link(task.id)}>关联</button>
                  <input placeholder="拆分后的新任务标题" value={splitTitles[task.id] ?? ''} onChange={(event) => setSplitTitles({ ...splitTitles, [task.id]: event.target.value })} />
                  <button className="secondary" onClick={() => split(task.id)}>拆分选中 Session</button>
                  <button className="secondary" onClick={() => loadCandidates(task.id)}>查找候选关联</button>
                  <button className="secondary" onClick={() => void suggestTagsForTask(task.id)}>建议标签</button>
                  <button className="secondary" onClick={() => void addManualTaskTag(task.id)}>手动标签</button>
                  <button onClick={() => handoff(task.id)}>生成交接包</button>
                </div>
                {(taskTags[task.id] ?? []).length > 0 && (
                  <div className="toolbar" style={{ marginTop: 8, flexWrap: 'wrap' }}>
                    {(taskTags[task.id] ?? []).map((b: any) => (
                      <span key={b.id} className="badge" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                        [{b.dimension}] {b.display_name} ({b.status})
                        {b.status !== 'confirmed' && (
                          <button className="secondary" style={{ padding: '1px 6px', fontSize: 11 }} onClick={() => void reviewTaskTag(task.id, b.id, 'confirm')}>确认</button>
                        )}
                        {b.status !== 'rejected' && (
                          <button className="secondary" style={{ padding: '1px 6px', fontSize: 11 }} onClick={() => void reviewTaskTag(task.id, b.id, 'reject')}>拒绝</button>
                        )}
                      </span>
                    ))}
                  </div>
                )}
                {(candidates[task.id] ?? []).map((candidate) => (
                  <div className={`row candidate-row provider-row ${providerClass(candidate.session.provider, 'provider-row')}`} key={candidate.session.id}>
                    <ProviderBadge value={candidate.session.provider} />
                    <div className="row-main">
                      <strong><span className="badge">{Math.round(candidate.confidence * 100)}%</span> {candidate.session.title || candidate.session.source_session_id}</strong>
                      <span className="row-subtitle">{(candidate.reasons ?? []).join('，')}</span>
                    </div>
                    <button className="secondary" onClick={() => reviewCandidate(task.id, candidate.session.id, 'link')}>确认关联</button>
                    <button className="secondary" onClick={() => reviewCandidate(task.id, candidate.session.id, 'ignore')}>忽略</button>
                  </div>
                ))}
              </div>
            </section>
          )
        })}
      </div>
    </div>
  )
}
