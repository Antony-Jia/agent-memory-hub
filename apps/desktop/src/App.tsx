import { HarnessProvider } from './components/Harness'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Layout } from './components/Layout'
import { Dashboard } from './pages/Dashboard'
import { Compression } from './pages/Compression'
import { Canvas } from './pages/Canvas'
import { Handoffs } from './pages/Handoffs'
import { History } from './pages/History'
import { Memories } from './pages/Memories'
import { Reports } from './pages/Reports'
import { Settings } from './pages/Settings'
import { Sources } from './pages/Sources'
import { Tasks } from './pages/Tasks'

export type CanvasSaveStatus = 'idle' | 'dirty' | 'saving' | 'saved' | 'error' | 'conflict'

export interface CanvasNavigationGuard {
  isDirty: () => boolean
  saveNow: () => Promise<boolean>
  getStatus: () => CanvasSaveStatus
}

export default function App() {
  return <HarnessProvider><Workspace /></HarnessProvider>
}

function Workspace() {
  const [compressionOpened, setCompressionOpened] = useState(false)
  const [page, setPage] = useState('Dashboard')
  const [canvasSaveStatus, setCanvasSaveStatus] = useState<CanvasSaveStatus>('idle')
  const canvasGuardRef = useRef<CanvasNavigationGuard | null>(null)
  const navigatingRef = useRef(false)
  const registerCanvasGuard = useCallback((guard: CanvasNavigationGuard | null) => {
    canvasGuardRef.current = guard
  }, [])

  const handleNavigate = useCallback(async (target: string) => {
    if (!target || target === page || navigatingRef.current) return
    if (page === 'Canvas' && canvasGuardRef.current?.isDirty()) {
      navigatingRef.current = true
      try {
        const status = canvasGuardRef.current.getStatus()
        if (status === 'conflict' || status === 'error') {
          if (!window.confirm('画布存在未解决的保存失败或版本冲突，确定放弃修改并离开画布吗？')) return
        } else {
          const saved = await canvasGuardRef.current.saveNow()
          if (!saved && !window.confirm('画布有未保存的修改且自动保存失败，确定放弃修改并离开画布吗？')) return
        }
      } finally {
        navigatingRef.current = false
      }
    }
    if (target === 'Compression') setCompressionOpened(true)
    setPage(target)
  }, [page])

  const navigateRef = useRef(handleNavigate)
  useEffect(() => {
    navigateRef.current = handleNavigate
  }, [handleNavigate])

  useEffect(() => {
    function onNavigate(event: Event) {
      const target = (event as CustomEvent<string>).detail
      if (target) void navigateRef.current(target)
    }
    window.addEventListener('amh:navigate', onNavigate)
    return () => window.removeEventListener('amh:navigate', onNavigate)
  }, [])

  return (
    <Layout
      page={page}
      onNavigate={(next) => { void handleNavigate(next) }}
      canvasDirty={page === 'Canvas' && ['dirty', 'saving', 'error', 'conflict'].includes(canvasSaveStatus)}
    >
      {page === 'Dashboard' && <Dashboard />}
      {compressionOpened && <div hidden={page !== 'Compression'}><Compression active={page === 'Compression'} /></div>}
      {page === 'History' && <History />}
      {page === 'Tasks' && <Tasks />}
      {page === 'Memories' && <Memories />}
      {page === 'Canvas' && (
        <Canvas
          onRegisterGuard={registerCanvasGuard}
          onSaveStateChange={setCanvasSaveStatus}
        />
      )}
      {page === 'Handoffs' && <Handoffs />}
      {page === 'Reports' && <Reports />}
      {page === 'Sources' && <Sources />}
      {page === 'Settings' && <Settings />}
    </Layout>
  )
}
