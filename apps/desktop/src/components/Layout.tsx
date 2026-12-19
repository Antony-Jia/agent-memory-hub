import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import { Icon, type IconName } from './Icon'

const groups = [
  { title: '工作区', items: [['Dashboard', '工作概览'], ['History', '会话历史'], ['Tasks', '任务管理'], ['Memories', '记忆']] },
  { title: '上下文', items: [['Compression', '手动压缩'], ['Canvas', '交接画布'], ['Handoffs', '交接记录']] },
  { title: '管理', items: [['Reports', '使用报告'], ['Sources', '数据源'], ['Settings', '设置']] },
] as const

type ThemeMode = 'dark' | 'light'

function initialTheme(): ThemeMode {
  const stored = localStorage.getItem('amh-theme')
  return stored === 'light' ? 'light' : 'dark'
}

export function Layout({ page, onNavigate, canvasDirty, children }: { page: string; onNavigate: (page: string) => void; canvasDirty?: boolean; children: ReactNode }) {
  const content = useRef<HTMLElement>(null)
  useLayoutEffect(() => { content.current?.scrollTo(0, 0) }, [page])
  const [theme, setTheme] = useState<ThemeMode>(initialTheme)
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    localStorage.setItem('amh-theme', theme)
  }, [theme])
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark"><Icon name="Memories" size={23} /></div>
          <strong>Agent Memory Hub</strong>
        </div>
        <nav aria-label="主导航">
          {groups.map(({ title, items }) => (
            <div className="nav-list" key={title}>
              <small>{title}</small>
              {items.map(([id, label]) => (
                <button key={id} className="nav" title={label} aria-label={label}
                  aria-current={page === id ? 'page' : undefined} onClick={() => onNavigate(id)}>
                  <Icon name={id} /><span>{label}</span>
                  {id === 'Canvas' && canvasDirty && <i title="未保存" aria-label="未保存" />}
                </button>
              ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-footer"><Icon name="shield" size={15} />本地存储 · 脱敏入库</div>
          <div className="themes" role="group" aria-label="外观">
            {(['light', 'dark'] as const).map(mode => (
              <button key={mode} aria-pressed={theme === mode} aria-label={mode === 'light' ? '浅色' : '深色'} onClick={() => setTheme(mode)}>
                <Icon name={mode === 'light' ? 'sun' : 'moon'} size={16} /><span>{mode === 'light' ? '浅色' : '深色'}</span>
              </button>
            ))}
          </div>
        </div>
      </aside>
      <main ref={content} className="content">{children}</main>
    </div>
  )
}

export function PageHeader({ title, subtitle, eyebrow, actions }: { title: string; subtitle?: string; eyebrow?: string; actions?: ReactNode }) {
  return (
    <header className="page-header">
      <div className="page-heading">
        {eyebrow && <div className="page-eyebrow">{eyebrow}</div>}
        <h1>{title}</h1>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  )
}

export function StatCard({ label, value, icon }: { label: string; value: string | number; icon?: IconName }) {
  return (
    <section className="card stat">
      <div className="stat-label">{label}</div>
      <strong>{value}</strong>
      {icon && <div className="stat-icon"><Icon name={icon} size={21} /></div>}
    </section>
  )
}

export function EmptyState({ text }: { text: string }) {
  return <div className="empty"><Icon name="inbox" size={24} />{text}</div>
}
