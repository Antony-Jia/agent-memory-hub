import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'
import { ProviderBadge, StatusBadge, providerClass } from '../components/ProviderBadge'
import { formatDateTime, formatNumber } from '../utils'

export function Sources() {
  const [sources, setSources] = useState<any[]>([])
  const [message, setMessage] = useState('')
  async function refresh() {
    setSources(await api.sourceStatus())
  }
  useEffect(() => { refresh().catch(console.error) }, [])
  async function discover() {
    await api.discoverSources()
    await refresh()
    setMessage('已完成本机 Agent 检测')
  }
  async function sync(id: string) {
    const result = await api.syncSource(id)
    setMessage(`同步完成：新增 ${result.inserted}，重复 ${result.duplicates}，错误 ${result.errors}`)
    await refresh()
  }
  async function syncAll() {
    const result = await api.syncAll()
    setMessage(`全量同步完成：新增 ${result.inserted}，重复 ${result.duplicates}，错误 ${result.errors}`)
    await refresh()
  }
  async function toggle(source: any) {
    await api.setSourceEnabled(source.id, !source.enabled)
    await refresh()
  }
  return (
    <div>
      <PageHeader
        eyebrow="Connectors"
        title="数据源"
        subtitle="管理本机 Agent 会话采集源。不同渠道使用不同颜色标识，便于快速分辨 Pi、Codex 和 Antigravity。"
        actions={<><button className="secondary" onClick={discover}>检测 Agent</button><button onClick={syncAll}>同步全部</button></>}
      />
      {message && <div className="toolbar"><span className="badge">{message}</span></div>}
      {sources.length === 0 && <EmptyState text="尚未发现数据源。点击“检测 Agent”扫描 Pi、Codex、Antigravity。" />}
      <div className="source-grid">
        {sources.map((source) => (
          <section className={`card source-card ${providerClass(source.provider, 'provider-accent')}`} key={source.id}>
            <div className="source-header">
              <div className="source-title">
                <ProviderBadge value={source.provider} />
                <div>
                  <h2>{source.display_name}</h2>
                  <div className="muted">{source.provider} / {source.surface}</div>
                </div>
              </div>
              <StatusBadge value={source.enabled ? source.status || 'enabled' : 'disabled'} />
            </div>
            <div className="source-body">
              <div className="muted">最近同步：{formatDateTime(source.last_sync_at)} · Parser：{source.parser_version || '未运行'}</div>
              <div className="source-path">{source.root_path}</div>
              <div className="source-stats">
                <div className="source-stat"><span>Events</span><strong>{formatNumber(source.event_count ?? 0)}</strong></div>
                <div className="source-stat"><span>Errors</span><strong>{formatNumber(source.parse_error_count ?? 0)}</strong></div>
                <div className="source-stat"><span>Collection</span><strong>{source.enabled ? '开启' : '关闭'}</strong></div>
              </div>
              <div className="source-actions">
                <button className="secondary" onClick={() => sync(source.id)}>手动同步</button>
                <button className="secondary" onClick={() => toggle(source)}>{source.enabled ? '关闭采集' : '开启采集'}</button>
              </div>
            </div>
          </section>
        ))}
      </div>
    </div>
  )
}
