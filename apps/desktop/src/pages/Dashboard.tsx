import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader, StatCard } from '../components/Layout'
import { Icon } from '../components/Icon'
import { StatusBadge, providerClass } from '../components/ProviderBadge'
import { navigateTo } from '../navigation'
import { formatDateTime, formatNumber } from '../utils'

type Source = { provider: string; sessions: number }

const sessionStatuses: Record<string, string> = {
  completed: '已完成', active: '进行中', running: '运行中', pending: '待处理', failed: '失败', archived: '已归档',
}

function Distribution({ sources }: { sources: Source[] }) {
  const total = sources.reduce((sum, item) => sum + item.sessions, 0)
  if (!total) return <EmptyState text="采集会话后可查看来源分布" />
  let offset = 0
  return (
    <div className="distribution">
      <div className="source-ring">
        <svg viewBox="0 0 100 100" aria-hidden="true">
          {sources.map(({ provider, sessions }) => {
            const share = sessions / total * 100
            const start = offset
            offset += share
            const gap = share === 100 ? 0 : Math.min(1, share / 3)
            return <circle key={provider} className={providerClass(provider)} cx="50" cy="50" r="43"
              pathLength="100" strokeDasharray={`${share - gap} 100`} strokeDashoffset={-start} />
          })}
        </svg>
        <strong>{formatNumber(total)}</strong>总会话
      </div>
      <div className="legend">
        {sources.map(({ provider, sessions }) => (
          <div key={provider} className={providerClass(provider)}>
            <i /><span>{provider}</span><b>{formatNumber(sessions)}</b>
          </div>
        ))}
      </div>
    </div>
  )
}

function Heading({ title, page }: { title: string; page?: string }) {
  return <div className="section-heading">
    <h2>{title}</h2>
    {page && <button className="link" aria-label={`查看全部${title}`} onClick={() => navigateTo(page)}>查看全部<Icon name="arrow" size={14} /></button>}
  </div>
}

export function Dashboard() {
  const [data, setData] = useState<any>()
  const [sessions, setSessions] = useState<any[]>([])
  const [pendingTasks, setPendingTasks] = useState<any[]>([])
  const [handoffs, setHandoffs] = useState<any[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    let current = true
    setLoading(true)
    setError('')
    Promise.all([api.dashboard(), api.sessions(), api.tasks(), api.handoffs()])
      .then(([stats, rows, taskRows, handoffRows]) => {
        if (!current) return
        setData(stats)
        setSessions(rows.slice(0, 8))
        setPendingTasks(taskRows.filter((task) => ['active', 'pending'].includes(task.status)).slice(0, 6))
        setHandoffs(handoffRows.slice(0, 5))
      })
      .catch((err) => { if (current) setError(String(err)) })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [revision])

  async function shutdownCheckpoint() {
    setSaving(true)
    try {
      const result = await api.shutdownCheckpoint()
      alert(`已保存 ${result.created} 个未完成任务的上下文检查点`)
    } catch (err) {
      alert(`保存失败，${err}`)
    } finally {
      setSaving(false)
    }
  }

  const toolCounts = data?.tool_counts ?? []
  const maxToolCount = Math.max(1, ...toolCounts.map((tool: any) => Number(tool.count) || 0))
  const refresh = () => setRevision(value => value + 1)
  return (
    <div className="dashboard" aria-busy={loading}>
      <PageHeader
        title="工作概览"
        subtitle={new Date().toLocaleDateString('zh-CN', { dateStyle: 'full' })}
        actions={<>
          <button className="secondary refresh" aria-label="刷新概览" title="刷新概览" disabled={loading} onClick={refresh}><Icon name="refresh" size={16} /></button>
          <button className="secondary" disabled={!data || saving} onClick={shutdownCheckpoint}><Icon name="save" size={16} />{saving ? '保存中…' : '关机前保存'}</button>
          <button onClick={() => navigateTo('History')}>从历史选材 →</button>
        </>}
      />
      {error && <div className="card connection" role="alert">
        <div><strong>概览加载失败</strong><p>请检查本地服务和连接设置。{error}</p></div>
        <button className="secondary" onClick={() => navigateTo('Settings')}>连接设置</button>
        <button onClick={refresh}>重试</button>
      </div>}
      <div className="grid cards">
        <StatCard icon="Sources" label="数据源" value={formatNumber(data?.counts?.sources)} />
        <StatCard icon="chat" label="会话总数" value={formatNumber(data?.counts?.sessions)} />
        <StatCard icon="pulse" label="事件总数" value={formatNumber(data?.counts?.events)} />
        <StatCard icon="Tasks" label="任务总数" value={formatNumber(data?.counts?.tasks)} />
      </div>
      {!data && loading && <div className="card empty" role="status">正在读取本地数据…</div>}
      {data && <div className="dashboard-grid">
        <div className="dashboard-column">
          <section className="card section-card">
            <Heading title="最近会话" page="History" />
            <div className="section-body">
              {!sessions.length && <div className="first-sync"><EmptyState text="同步本机数据源，开始查看会话历史" />
                <button className="secondary" onClick={() => navigateTo('Sources')}>管理数据源<Icon name="arrow" size={15} /></button>
              </div>}
              {sessions.map(session => (
                <button key={session.id} className="row session-row" onClick={() => {
                  localStorage.setItem('amh:history-focus', JSON.stringify({ session_id: session.id }))
                  navigateTo('History')
                }}>
                  <span className={`session-icon ${providerClass(session.provider)}`}><Icon name="chat" size={17} /></span>
                  <span className="row-main">
                    <strong title={session.title}>{session.title || session.source_session_id}</strong>
                    <span className="row-subtitle">{[session.provider, session.surface, sessionStatuses[session.status] ?? session.status].filter(Boolean).join(' · ')}</span>
                  </span>
                  <span className="row-meta">{formatDateTime(session.updated_at)}</span>
                </button>
              ))}
            </div>
          </section>
          <section className="card section-card">
            <Heading title="最近交接包" page="Handoffs" />
            <div className="section-body">
              {!handoffs.length && <EmptyState text="尚未生成上下文快照" />}
              {handoffs.map(handoff => (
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
        </div>
        <div className="dashboard-column">
          <section className="card section-card">
            <Heading title="会话来源" />
            <Distribution sources={data.sessions_by_provider ?? []} />
          </section>
          <section className="card section-card">
            <Heading title="工具使用次数" />
            <div className="section-body tools">
              {!toolCounts.length && <EmptyState text="暂无工具使用数据" />}
              {toolCounts.map(({ name, count }: { name: string; count: number }) => (
                <div className="tool" key={name}>
                  <span title={name}>{name}</span><b>{formatNumber(count)}</b>
                  <div className="metric-track"><div style={{ width: `${count / maxToolCount * 100}%` }} /></div>
                </div>
              ))}
            </div>
          </section>
          <section className="card section-card">
            <Heading title="未完成任务" page="Tasks" />
            <div className="section-body">
              {!pendingTasks.length && <EmptyState text="暂无未完成任务" />}
              {pendingTasks.map(task => (
                <div className="row" key={task.id}>
                  <div className="row-main"><strong>{task.title}</strong><span className="row-subtitle">{formatNumber(task.sessions?.length ?? 0)} 个关联会话</span></div>
                  <StatusBadge value={task.status} label={task.status === 'active' ? '进行中' : '待处理'} />
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>}
    </div>
  )
}
