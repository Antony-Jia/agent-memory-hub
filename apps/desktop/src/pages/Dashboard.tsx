import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader, StatCard } from '../components/Layout'
import { ProviderBadge, StatusBadge, providerClass } from '../components/ProviderBadge'
import { formatDateTime, formatNumber } from '../utils'

export function Dashboard() {
  const [data, setData] = useState<any>()
  const [sessions, setSessions] = useState<any[]>([])
  const [pendingTasks, setPendingTasks] = useState<any[]>([])
  const [handoffs, setHandoffs] = useState<any[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    Promise.all([api.dashboard(), api.sessions(), api.tasks(), api.handoffs()])
      .then(([stats, rows, taskRows, handoffRows]) => {
        setData(stats)
        setSessions(rows.slice(0, 8))
        setPendingTasks(taskRows.filter((task) => ['active', 'pending'].includes(task.status)).slice(0, 6))
        setHandoffs(handoffRows.slice(0, 5))
      })
      .catch((err) => setError(String(err)))
  }, [])
  async function shutdownCheckpoint() {
    const result = await api.shutdownCheckpoint()
    alert(`已保存 ${result.created} 个未完成任务的上下文检查点`)
  }
  if (error) return <EmptyState text={`无法连接本地服务：${error}`} />
  const toolCounts = data?.tool_counts ?? []
  const maxToolCount = Math.max(1, ...toolCounts.map((tool: any) => Number(tool.count) || 0))
  return (
    <div>
      <PageHeader
        eyebrow="Overview"
        title="今日工作概览"
        subtitle="统一查看本机各个 Agent 的会话、任务、交接包和工具使用，所有数据默认保存在本机。"
        actions={<button onClick={shutdownCheckpoint}>关机前保存</button>}
      />
      <div className="grid cards">
        <StatCard label="数据源" value={data ? formatNumber(data.counts?.sources) : '—'} />
        <StatCard label="Sessions" value={data ? formatNumber(data.counts?.sessions) : '—'} />
        <StatCard label="事件" value={data ? formatNumber(data.counts?.events) : '—'} />
        <StatCard label="任务" value={data ? formatNumber(data.counts?.tasks) : '—'} />
      </div>
      <div className="dashboard-grid">
        <section className="card section-card dashboard-recent">
          <div className="section-heading">
            <div><h2>最近活动</h2><p>按更新时间排列的最新 Agent 会话</p></div>
          </div>
          <div className="section-body">
            {sessions.length === 0 && <EmptyState text="尚未采集历史，请先在 Sources 页面同步。" />}
            {sessions.map((session) => (
              <div className={`row provider-row ${providerClass(session.provider, 'provider-row')}`} key={session.id}>
                <ProviderBadge value={session.provider} />
                <div className="row-main">
                  <strong>{session.title || session.source_session_id}</strong>
                  <span className="row-subtitle">{session.surface || 'agent'} · {session.status || 'unknown'}</span>
                </div>
                <span className="row-meta">{formatDateTime(session.updated_at)}</span>
              </div>
            ))}
          </div>
        </section>

        <section className="card section-card">
          <div className="section-heading"><div><h2>未完成任务</h2><p>需要继续推进或交接的工作</p></div></div>
          <div className="section-body">
            {pendingTasks.length === 0 && <EmptyState text="暂无未完成任务。" />}
            {pendingTasks.map((task) => (
              <div className="row" key={task.id}>
                <div className="row-main"><strong>{task.title}</strong><span className="row-subtitle">{formatNumber(task.sessions?.length ?? 0)} 个关联 Session</span></div>
                <StatusBadge value={task.status} />
              </div>
            ))}
          </div>
        </section>

        <section className="card section-card">
          <div className="section-heading"><div><h2>最近交接包</h2><p>最近生成的上下文快照</p></div></div>
          <div className="section-body">
            {handoffs.length === 0 && <EmptyState text="尚未生成上下文快照。" />}
            {handoffs.map((handoff) => (
              <div className="row" key={handoff.id}>
                <div className="row-main">
                  <strong>{handoff.content_json?.task?.title || handoff.target_agent || '未指定目标 Agent'}</strong>
                  <span className="row-subtitle">{handoff.target_agent || '未指定目标'}</span>
                </div>
                <span className="row-meta">{formatDateTime(handoff.created_at)}</span>
              </div>
            ))}
          </div>
        </section>

        <section className="card section-card">
          <div className="section-heading"><div><h2>工具使用</h2><p>采集事件中的高频工具</p></div></div>
          <div className="section-body">
            {toolCounts.length === 0 && <EmptyState text="暂无工具使用数据。" />}
            {toolCounts.map((tool: any) => {
              const count = Number(tool.count) || 0
              return (
                <div className="row" key={tool.name}>
                  <div className="row-main">
                    <strong>{tool.name}</strong>
                    <span className="metric-track"><span className="metric-fill" style={{ width: `${Math.max(4, (count / maxToolCount) * 100)}%` }} /></span>
                  </div>
                  <span className="row-meta">{formatNumber(count)}</span>
                </div>
              )
            })}
          </div>
        </section>
      </div>
    </div>
  )
}
