import type { CanvasHandoffItem } from '../utils/canvasHandoff'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'
import { ProviderBadge, providerClass } from '../components/ProviderBadge'
import { SessionTrace } from '../components/SessionTrace'
import { formatDateTime } from '../utils'

function BranchNode({ node, byId }: { node: any; byId: Map<string, any> }) {
  return (
    <li>
      <span className={node.active ? 'branch active-branch' : 'branch'}>{node.type} / {node.actor}</span>
      {node.children?.length > 0 && (
        <ul>
          {node.children.map((id: string) => {
            const child = byId.get(id)
            return child ? <BranchNode key={id} node={child} byId={byId} /> : null
          })}
        </ul>
      )}
    </li>
  )
}

export function History() {
  const [sessions, setSessions] = useState<any[]>([])
  const [provider, setProvider] = useState('')
  const [projectId, setProjectId] = useState('')
  const [taskId, setTaskId] = useState('')
  const [eventType, setEventType] = useState('')
  const [day, setDay] = useState('')
  const [projects, setProjects] = useState<any[]>([])
  const [tasks, setTasks] = useState<any[]>([])
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<any[]>([])
  const [picks, setPicks] = useState<Record<string, CanvasHandoffItem[]>>({})
  const requestId = useRef(0)
  const [selected, setSelected] = useState<any>()
  useEffect(() => {
    api.projects().then(setProjects).catch(console.error)
    api.tasks().then(setTasks).catch(console.error)
    try {
      const raw = localStorage.getItem('amh:history-focus')
      if (!raw) return
      localStorage.removeItem('amh:history-focus')
      const focus = JSON.parse(raw)
      if (focus?.session_id) {
        const id = ++requestId.current
        Promise.all([api.session(focus.session_id), api.branches(focus.session_id).catch(() => null)])
          .then(async ([session, branches]) => {
            const wanted = new Set((focus.event_ids ?? []).map(String))
            let merged = session
            let pages = 0
            while (wanted.size && merged?.has_more && merged?.next_cursor && pages < 10) {
              const loaded = new Set((merged.events ?? []).map((event: any) => String(event.id)))
              if ([...wanted].every((id) => loaded.has(id))) break
              const page = await api.sessionEvents(merged.id, { cursor: merged.next_cursor, limit: 200 })
              merged = {
                ...merged,
                events: [...(merged.events ?? []), ...(page.items ?? [])],
                has_more: page.has_more,
                next_cursor: page.next_cursor,
                coverage: page.coverage,
              }
              pages += 1
            }
            if (requestId.current === id) setSelected({ ...merged, branchTree: branches, __highlight: focus.event_ids ?? [] })
          })
          .catch(console.error)
      }
    } catch {
      // ignore malformed focus payload
    }
  }, [])
  useEffect(() => {
    api.sessions({ provider, project_id: projectId, task_id: taskId, event_type: eventType, day }).then(setSessions).catch(console.error)
  }, [provider, projectId, taskId, eventType, day])
  async function search() {
    if (!query.trim()) return setResults([])
    const response = await api.search(query)
    setResults(response.results)
  }
  async function openSession(item: any) {
    const id = ++requestId.current
    const sessionId = item.session_id || item.id
    if (!sessionId) return setSelected({ events: [item] })
    const [session, branches] = await Promise.all([api.session(sessionId), api.branches(sessionId).catch(() => null)])
    if (requestId.current === id) setSelected({ ...session, branchTree: branches })
  }
  async function loadMoreEvents() {
    if (!selected?.id || !selected?.next_cursor) return
    const id = requestId.current
    const page = await api.sessionEvents(selected.id, { cursor: selected.next_cursor, limit: 200 })
    if (requestId.current !== id) return
    setSelected({
      ...selected,
      events: [...(selected.events ?? []), ...(page.items ?? [])],
      has_more: page.has_more,
      next_cursor: page.next_cursor,
      coverage: page.coverage,
    })
  }
  async function syncTranscript() {
    if (!selected?.id) return
    const id = requestId.current
    await api.syncTranscript(selected.id)
    if (requestId.current === id) await openSession(selected)
  }
  const branchById = new Map<string, any>((selected?.branchTree?.nodes ?? []).map((node: any) => [node.id, node]))
  const branchRoots = selected?.branchTree?.roots ?? []
  return (
    <div>
      <PageHeader
        eyebrow="Timeline"
        title="会话历史"
        subtitle="检索各个 Agent 的会话，查看执行时间线和事件详情。"
      />
      <div className="card filter-panel">
        <select value={provider} onChange={(event) => setProvider(event.target.value)}>
          <option value="">全部 Agent</option>
          <option value="pi">Pi</option>
          <option value="codex">Codex</option>
          <option value="antigravity">Antigravity</option>
        </select>
        <select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          <option value="">全部项目</option>
          {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
        <select value={taskId} onChange={(event) => setTaskId(event.target.value)}>
          <option value="">全部任务</option>
          {tasks.map((task) => <option key={task.id} value={task.id}>{task.title}</option>)}
        </select>
        <select value={eventType} onChange={(event) => setEventType(event.target.value)}>
          <option value="">全部事件</option>
          <option value="command.exec">命令执行</option>
          <option value="file.read">文件读取</option>
          <option value="file.write">文件修改</option>
          <option value="mcp.call">MCP 调用</option>
          <option value="tool.error">工具失败</option>
        </select>
        <input type="date" value={day} onChange={(event) => setDay(event.target.value)} />
        <input placeholder="全文搜索过去任何一次 Agent 对话" value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && search()} />
        <button onClick={search}>搜索</button>
      </div>
      <div className="split history-split">
        <div className="card list">
          {(results.length ? results : sessions).map((item: any) => {
            const badgeValue = item.provider || item.event_type
            return (
              <button className={`row clickable provider-row ${providerClass(item.provider, 'provider-row')} ${selected?.id && selected.id === item.id ? 'selected' : ''}`} key={item.id} onClick={() => openSession(item)}>
                <ProviderBadge value={badgeValue} />
                <div className="row-main">
                  <strong>{item.title || item.content_text || item.source_session_id}</strong>
                  <span className="row-subtitle">{item.surface || item.event_type || 'agent session'} · {item.status || 'recorded'}</span>
                </div>
                <span className="row-meta">{picks[item.session_id || item.id]?.length ? '已选 ' + picks[item.session_id || item.id].length + ' 项' : formatDateTime(item.updated_at || item.timestamp)}</span>
              </button>
            )
          })}
          {!results.length && !sessions.length && <EmptyState text="暂无历史记录" />}
        </div>
        <div className="card detail">
          {!selected && <EmptyState text="选择左侧会话，查看过程或选取材料" />}
          {selected && (
            <>
              <div className="detail-actions">
                {selected.source_metadata?.transcript_path && <button className="secondary" onClick={syncTranscript}>同步 Transcript</button>}
              </div>
              <SessionTrace key={selected.id ?? 'event-detail'}
                items={picks[selected.id] ?? []}
                setItems={(update) => setPicks((previous) => ({
                  ...previous, [selected.id]: typeof update === 'function' ? update(previous[selected.id] ?? []) : update,
                }))}
                session={selected} events={selected.events ?? []} usage={selected.usage} highlightEventIds={selected.__highlight} taskId={taskId || undefined} />
              {selected.has_more && <button className="secondary" onClick={loadMoreEvents}>继续加载后续事件（已加载 {selected.events?.length ?? 0}/{selected.coverage?.total_events ?? '?'}）</button>}
              {(selected.artifacts ?? []).length > 0 && (
                <details className="secondary-details">
                  <summary>文件操作与产物（{selected.artifacts.length}）</summary>
                  {(selected.artifacts ?? []).map((artifact: any) => (
                    <div className="muted" key={artifact.id}>{artifact.operation} / {artifact.path}</div>
                  ))}
                </details>
              )}
              {branchRoots.length > 0 && (
                <details className="secondary-details">
                  <summary>分支关系</summary>
                  <ul className="branch-tree">
                    {branchRoots.map((id: string) => {
                      const node = branchById.get(id)
                      return node ? <BranchNode key={id} node={node} byId={branchById} /> : null
                    })}
                  </ul>
                </details>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
