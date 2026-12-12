import { useEffect, useState, type ReactNode } from 'react'

const nav = [
  { id: 'Dashboard', label: 'Dashboard', caption: '今日概览' },
  { id: 'History', label: 'History', caption: '统一历史' },
  { id: 'Tasks', label: 'Tasks', caption: '任务管理' },
  { id: 'Memories', label: 'Memories', caption: '记忆复核' },
  { id: 'Canvas', label: 'Canvas', caption: '交接画布' },
  { id: 'Handoffs', label: 'Handoffs', caption: '上下文交接' },
  { id: 'Reports', label: 'Reports', caption: '统计报告' },
  { id: 'Sources', label: 'Sources', caption: '数据源' },
  { id: 'Settings', label: 'Settings', caption: '设置' },
]

type ThemeMode = 'dark' | 'light'

function initialTheme(): ThemeMode {
  const stored = localStorage.getItem('amh-theme')
  return stored === 'light' ? 'light' : 'dark'
}

export function Layout({ page, onNavigate, canvasDirty, children }: { page: string; onNavigate: (page: string) => void; canvasDirty?: boolean; children: ReactNode }) {
  const [theme, setTheme] = useState<ThemeMode>(initialTheme)
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    localStorage.setItem('amh-theme', theme)
  }, [theme])
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">AM</div>
          <div className="brand-copy">
            <strong>Agent Memory Hub</strong>
            <span>local-first context</span>
          </div>
        </div>
        <nav className="nav-list">
          {nav.map((item) => (
            <button key={item.id} className={page === item.id ? 'nav active' : 'nav'} onClick={() => onNavigate(item.id)}>
              <span className="nav-dot" />
              <span className="nav-copy">
                <strong>{item.label}</strong>
                <small>{`${item.caption}${item.id === 'Canvas' && canvasDirty ? ' · 未保存' : ''}`}</small>
              </span>
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <button className="theme-toggle" type="button" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
            <span className="theme-swatch" />
            {theme === 'dark' ? '白色主题' : '深色主题'}
          </button>
          <div className="sidebar-footer">
            <span className="privacy-dot" />
            本地存储 · 脱敏入库
          </div>
        </div>
      </aside>
      <main className="content">{children}</main>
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

export function StatCard({ label, value }: { label: string; value: string | number }) {
  return (
    <section className="card stat">
      <div className="stat-label">{label}</div>
      <strong>{value}</strong>
    </section>
  )
}

export function EmptyState({ text }: { text: string }) {
  return <div className="empty">{text}</div>
}
