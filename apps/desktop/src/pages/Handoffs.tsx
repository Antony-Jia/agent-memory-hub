import { HarnessButton } from '../components/Harness'
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'
import { ProviderBadge, providerClass } from '../components/ProviderBadge'
import { formatDateTime } from '../utils'

function renderItem(item: any): string {
  if (typeof item === 'string') return item
  return item?.text ?? item?.subject ?? JSON.stringify(item)
}

function DiffColumn({ title, added, removed }: { title: string; added?: any[]; removed?: any[] }) {
  const plus = added ?? []
  const minus = removed ?? []
  const empty = !plus.length && !minus.length
  return (
    <div>
      <strong>{title}{empty ? '（无变化）' : ''}</strong>
      {plus.slice(0, 6).map((item: any, index: number) => <span key={`a-${index}`}>+ {renderItem(item)}</span>)}
      {minus.slice(0, 6).map((item: any, index: number) => <span key={`r-${index}`}>− {renderItem(item)}</span>)}
      {(plus.length > 6 || minus.length > 6) && <span>…共 {plus.length + minus.length} 项变化</span>}
    </div>
  )
}

export function Handoffs() {
  const [feedback, setFeedback] = useState('')
  const [items, setItems] = useState<any[]>([])
  const [selected, setSelected] = useState<any>()
  const [compareA, setCompareA] = useState('')
  const [compareB, setCompareB] = useState('')
  const [diff, setDiff] = useState('')
  const [exports, setExports] = useState<any>()
  const [projects, setProjects] = useState<any[]>([])
  const [projectId, setProjectId] = useState('')
  const [tasks, setTasks] = useState<any[]>([])
  const [taskId, setTaskId] = useState('')
  const [kind, setKind] = useState('')
  const [outputNodeId, setOutputNodeId] = useState('')
  const [comparison, setComparison] = useState<any>()
  async function refresh() {
    const rows = await api.handoffs({
      project_id: projectId || undefined,
      task_id: taskId || undefined,
      kind: kind || undefined,
      output_node_id: outputNodeId || undefined,
    })
    setItems(rows)
  }
  useEffect(() => {
    api.projects().then(setProjects).catch(console.error)
    api.tasks().then(setTasks).catch(console.error)
    refresh().catch(console.error)
  }, [])
  useEffect(() => { refresh().catch(console.error) }, [projectId, taskId, kind])
  async function copyPrompt(id: string) {
    const text = await api.handoffPrompt(id)
    await navigator.clipboard.writeText(text)
    setFeedback('已复制交接消息')
  }
  async function exportSelected(id: string) {
    setExports(await api.exportHandoff(id))
  }
  async function compare() {
    if (!compareA || !compareB || compareA === compareB) return
    const result = await api.compareHandoffs(compareA, compareB)
    setDiff(result.diff)
    setComparison(result)
  }
  return (
    <div>
      <PageHeader
        eyebrow="Context Handoff"
        title="上下文交接"
        subtitle="查看、复制、导出和对比上下文快照，让任务可以跨 Agent 延续。"
      />
      <div className="card filter-panel">
        <select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
          <option value="">全部项目</option>
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name || p.id}</option>)}
        </select>
        <select value={taskId} onChange={(event) => setTaskId(event.target.value)}>
          <option value="">全部任务</option>
          {tasks.map((task) => <option key={task.id} value={task.id}>{task.title}</option>)}
        </select>
        <select value={kind} onChange={(event) => setKind(event.target.value)}>
          <option value="">全部快照类型</option>
          <option value="manual">manual</option>
          <option value="periodic">periodic</option>
          <option value="shutdown">shutdown</option>
          <option value="legacy">legacy</option>
        </select>
        <input placeholder="输出节点 ID（可选）" value={outputNodeId} onChange={(event) => setOutputNodeId(event.target.value)} onKeyDown={(event) => event.key === 'Enter' && refresh()} />
        <button className="secondary" onClick={refresh}>筛选</button>
      </div>
      <div className="card filter-panel compare-panel">
        <select value={compareA} onChange={(event) => setCompareA(event.target.value)}><option value="">快照 A</option>{items.map((item) => <option key={item.id} value={item.id}>{item.created_at} / {item.content_json?.task?.title || item.content_json?.canvas?.title || '独立画布快照'}</option>)}</select>
        <select value={compareB} onChange={(event) => setCompareB(event.target.value)}><option value="">快照 B</option>{items.map((item) => <option key={item.id} value={item.id}>{item.created_at} / {item.content_json?.task?.title || item.content_json?.canvas?.title || '独立画布快照'}</option>)}</select>
        <button className="secondary" onClick={compare}>对比快照</button>
      </div>
      {diff && (
        <section className="card section-card">
          <div className="section-heading"><div><h2>快照差异</h2><p>两个上下文快照之间的分区对比与 Markdown diff</p></div></div>
          <div className="section-body">
            {comparison?.v1_evidence_missing && <p className="settings-note">至少一个旧 v1 快照缺少逐条证据；以下比较仅基于正文和可用字段，建议重新生成快照以恢复证据绑定。</p>}
            {comparison && (
              <div className="compare-summary">
                <DiffColumn title="新增决定" added={comparison.decisions?.added} />
                <DiffColumn title="移除决定" removed={comparison.decisions?.removed} />
                <DiffColumn title="约束变化" added={comparison.constraints?.added} removed={comparison.constraints?.removed} />
                <DiffColumn title="待办变化" added={comparison.pending?.added} removed={comparison.pending?.removed} />
                <DiffColumn title="失败尝试变化" added={comparison.failed_attempts?.added} removed={comparison.failed_attempts?.removed} />
                <DiffColumn title="冲突/改口" added={comparison.conflicts?.added} removed={comparison.conflicts?.removed} />
                <DiffColumn title="出处会话" added={comparison.sources?.added} removed={comparison.sources?.removed} />
                <div><strong>预算</strong><span>{comparison.budget?.a?.actual_tokens ?? '—'} → {comparison.budget?.b?.actual_tokens ?? '—'}</span></div>
              </div>
            )}
            <pre className="markdown">{diff || '无差异'}</pre>
          </div>
        </section>
      )}
      <div className="split">
        <div className="card list">
          {items.length === 0 && <EmptyState text="尚未生成上下文快照。" />}
          {items.map((item) => {
            const provider = item.content_json?.source_sessions?.[0]?.provider || item.target_agent
            return (
              <button className={`row clickable handoff-list-row provider-row ${providerClass(provider, 'provider-row')} ${selected?.id === item.id ? 'selected' : ''}`} key={item.id} onClick={() => { setSelected(item); setExports(undefined); setFeedback('') }}>
                <ProviderBadge value={provider} />
                <div className="row-main">
                  <strong>{item.content_json?.task?.title || item.content_json?.canvas?.title || '独立画布快照'}</strong>
                  <span className="row-subtitle">{item.kind || 'legacy'} · {item.task_id ? '任务' : '独立画布'} · v{item.package_version || 1} · {item.target_agent ? `目标：${item.target_agent}` : '未指定目标 Agent'}</span>
                </div>
                <span className="row-meta">{formatDateTime(item.created_at)}</span>
              </button>
            )
          })}
        </div>
        <div className="card detail">
          {!selected && <EmptyState text="选择快照查看 Markdown，支持一键复制和导出。" />}
          {selected && (
            <>
              <div className="toolbar">
                <HarnessButton primary title="交接快照" text={selected.content_markdown} target={selected.target_agent}
                  projectId={selected.project_id || tasks.find((t) => t.id === selected.task_id)?.project_id} />
                <button className="secondary" onClick={() => copyPrompt(selected.id).catch(() => setFeedback('复制失败，请手动选择正文'))}>复制交接消息</button>
                <button className="secondary" onClick={() => exportSelected(selected.id)}>导出 JSON/Markdown</button>
              </div>
              {feedback && <p role="status">{feedback}</p>}
              {exports && <div className="export-paths">JSON：{exports.json}<br />Markdown：{exports.markdown}</div>}
              {(selected.content_json?.source_sessions ?? []).filter((session: any) => session.resume_command).map((session: any) => (
                <div className={`row provider-row ${providerClass(session.provider, 'provider-row')}`} key={session.session_id}>
                  <ProviderBadge value={session.provider} />
                  <div className="row-main"><strong>{session.provider} 原生恢复命令</strong><span className="row-subtitle">{session.resume_command}</span></div>
                  <button className="secondary" onClick={() => navigator.clipboard.writeText(session.resume_command)}>复制命令</button>
                </div>
              ))}
              {(selected.content_json?.attempts ?? []).length > 0 && (
                <section>
                  <h3>操作与失败过程（{selected.content_json.attempts.length}）</h3>
                  {selected.content_json.attempts.map((attempt: any, idx: number) => (
                    <div className="row" key={idx}>
                      <div className="row-main">
                        <strong>[{attempt.outcome}] {attempt.action}{attempt.count > 1 ? ` ×${attempt.count}` : ''}</strong>
                        <span className="row-subtitle">{attempt.observed}{attempt.avoid_if ? ` · 避坑：${attempt.avoid_if}` : ''}</span>
                      </div>
                    </div>
                  ))}
                </section>
              )}
              <pre className="markdown handoff-markdown">{selected.content_markdown}</pre>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
