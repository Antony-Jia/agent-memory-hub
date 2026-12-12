import { useState } from 'react'
import { Layout } from './components/Layout'
import { Dashboard } from './pages/Dashboard'
import { Canvas } from './pages/Canvas'
import { Handoffs } from './pages/Handoffs'
import { History } from './pages/History'
import { Memories } from './pages/Memories'
import { Reports } from './pages/Reports'
import { Settings } from './pages/Settings'
import { Sources } from './pages/Sources'
import { Tasks } from './pages/Tasks'

export default function App() {
  const [page, setPage] = useState('Dashboard')
  return (
    <Layout page={page} onNavigate={setPage}>
      {page === 'Dashboard' && <Dashboard />}
      {page === 'History' && <History />}
      {page === 'Tasks' && <Tasks />}
      {page === 'Memories' && <Memories />}
      {page === 'Canvas' && <Canvas />}
      {page === 'Handoffs' && <Handoffs />}
      {page === 'Reports' && <Reports />}
      {page === 'Sources' && <Sources />}
      {page === 'Settings' && <Settings />}
    </Layout>
  )
}
