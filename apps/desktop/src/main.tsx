import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { initDesktopApi } from './api/client'
import './styles.css'

async function bootstrap() {
  const root = ReactDOM.createRoot(document.getElementById('root')!)
  root.render(
    <main style={{ display: 'grid', minHeight: '100vh', placeItems: 'center', color: 'var(--muted)' }}>
      正在启动本地 Agent Memory Hub 服务…
    </main>
  )
  await initDesktopApi()
  root.render(
    <React.StrictMode>
      <App />
    </React.StrictMode>
  )
}

void bootstrap()
