import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { PageHeader, StatCard } from '../components/Layout'
import { ProviderBadge, providerClass } from '../components/ProviderBadge'
import { formatNumber } from '../utils'

export function Reports() {
  const [daily, setDaily] = useState<any>()
  const [usage, setUsage] = useState<any>()
  const [weekly, setWeekly] = useState<any>()
  useEffect(() => {
    Promise.all([api.dailyReport(), api.usageReport(), api.weeklyReport()]).then(([report, usageReport, weeklyReport]) => {
      setDaily(report)
      setUsage(usageReport)
      setWeekly(weeklyReport)
    }).catch(console.error)
  }, [])
  return (
    <div>
      <PageHeader
        eyebrow="Analytics"
        title="使用报告"
        subtitle="按天、周和渠道查看 Agent 使用量、任务进展与 token 消耗。"
      />
      <div className="grid cards stats-grid-five">
        <StatCard label="今日 Sessions" value={formatNumber(daily?.session_count)} />
        <StatCard label="完成任务" value={formatNumber(daily?.completed_tasks)} />
        <StatCard label="进行中任务" value={formatNumber(daily?.pending_tasks)} />
        <StatCard label="Total Tokens" value={formatNumber(usage?.totals?.total_tokens)} />
        <StatCard label="7 日 Sessions" value={formatNumber(weekly?.session_count)} />
      </div>
      <div className="reports-grid">
        <section className="card section-card">
          <div className="section-heading"><div><h2>每周统计</h2><p>{weekly?.start_date ?? '—'} 至 {weekly?.end_date ?? '—'}</p></div></div>
          <div className="section-body">
            <div className="row"><span>完成 / 失败 / 进行中</span><span className="row-meta">{weekly?.completed_tasks ?? 0} / {weekly?.failed_tasks ?? 0} / {weekly?.pending_tasks ?? 0}</span></div>
            <div className="row"><span>7 日 Tokens</span><span className="row-meta">{formatNumber(weekly?.usage?.totals?.total_tokens ?? 0)}</span></div>
            {Object.entries(weekly?.sessions_by_provider ?? {}).map(([provider, count]) => (
              <div className={`row provider-row ${providerClass(provider, 'provider-row')}`} key={provider}>
                <ProviderBadge value={provider} />
                <div className="row-main"><strong>{provider}</strong><span className="row-subtitle">sessions by provider</span></div>
                <span className="row-meta">{formatNumber(Number(count))} 次</span>
              </div>
            ))}
          </div>
        </section>
        <section className="card section-card">
          <div className="section-heading"><div><h2>日报</h2><p>本地自动生成的每日摘要</p></div></div>
          <div className="section-body"><pre className="markdown report-markdown">{daily?.markdown ?? '暂无日报数据'}</pre></div>
        </section>
      </div>
    </div>
  )
}
