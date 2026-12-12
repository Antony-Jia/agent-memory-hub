import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent as ReactDragEvent } from 'react'
import ReactFlow, {
  Background,
  Controls,
  ReactFlowProvider,
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
} from 'reactflow'
import 'reactflow/dist/style.css'
import { api } from '../api/client'
import type { CanvasNavigationGuard, CanvasSaveStatus } from '../App'
import { EmptyState, PageHeader } from '../components/Layout'
import { consumeCanvasItems, peekCanvasItems } from '../utils/canvasHandoff'
import { navigateTo } from '../navigation'

function businessNodes(nodes: Node[]) {
  return nodes.map((node) => ({
    id: node.id,
    type: node.data.nodeType,
    label: node.data.label,
    data: node.data.payload ?? {},
    position: { x: node.position.x, y: node.position.y },
  }))
}

function businessEdges(edges: Edge[]) {
  return edges.map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: edge.data?.edgeType ?? 'include',
    pinned: Boolean(edge.data?.pinned),
  }))
}

function graphSignature(nodes: Node[], edges: Edge[]) {
  return JSON.stringify({ nodes: businessNodes(nodes), edges: businessEdges(edges) })
}

function toFlow(graph: any): { nodes: Node[]; edges: Edge[] } {
  const nodes = (graph?.nodes ?? []).map((node: any, index: number) => ({
    id: node.id,
    position: { x: node.position?.x ?? (index % 4) * 220, y: node.position?.y ?? Math.floor(index / 4) * 130 },
    data: { label: node.label || `${node.type}:${node.id}`, nodeType: node.type, payload: node.data ?? {} },
    type: node.type === 'context' ? 'output' : 'default',
  }))
  const edges = (graph?.edges ?? []).map((edge: any, index: number) => ({
    id: edge.id || `e-${edge.source}-${edge.target}-${index}`,
    source: edge.source,
    target: edge.target,
    label: `${edge.type}${edge.pinned ? ' · pinned' : ''}`,
    data: { edgeType: edge.type, pinned: edge.pinned },
    animated: edge.type === 'exclude',
  }))
  return { nodes, edges }
}

function isRevisionConflict(error: unknown): boolean {
  const text = String((error as Error)?.message ?? error)
  return text.includes('REVISION_CONFLICT')
}

function parseApiError(error: unknown): { code: string; message: string; details: Record<string, unknown> } {
  const text = String((error as Error)?.message ?? error)
  try {
    const parsed = JSON.parse(text)
    const detail = parsed?.detail ?? parsed
    if (detail && typeof detail === 'object') {
      return {
        code: String(detail.code ?? 'ERROR'),
        message: String(detail.message ?? text),
        details: (detail.details ?? {}) as Record<string, unknown>,
      }
    }
  } catch {
    // not JSON
  }
  return { code: 'ERROR', message: text, details: {} }
}

const PURPOSES = [
  { value: 'continue', label: '继续任务' },
  { value: 'review', label: '审查与验收' },
  { value: 'handoff', label: '交接摘要' },
]

interface CanvasProps {
  onRegisterGuard?: (guard: CanvasNavigationGuard | null) => void
  onSaveStateChange?: (state: CanvasSaveStatus) => void
}

function CanvasInner({ onRegisterGuard, onSaveStateChange }: CanvasProps) {
  const { screenToFlowPosition } = useReactFlow()
  const [tasks, setTasks] = useState<any[]>([])
  const [taskId, setTaskId] = useState('')
  const [canvases, setCanvases] = useState<any[]>([])
  const [canvas, setCanvas] = useState<any>()
  const [nodes, setNodes] = useState<Node[]>([])
  const [edges, setEdges] = useState<Edge[]>([])
  const [selectedEdge, setSelectedEdge] = useState<Edge | null>(null)
  const [inspectedId, setInspectedId] = useState<string | null>(null)
  const selectedNode = nodes.find(node => node.id === inspectedId)
  const [outputNodeId, setOutputNodeId] = useState('')
  const [budget, setBudget] = useState(8000)
  const [useLlm, setUseLlm] = useState(false)
  const [targetAgent, setTargetAgent] = useState('')
  const [purpose, setPurpose] = useState('continue')
  const [model, setModel] = useState('')
  const [strict, setStrict] = useState(false)
  const [preview, setPreview] = useState<any>()
  const [previewSignature, setPreviewSignature] = useState('')
  const [previewGraphSignature, setPreviewGraphSignature] = useState('')
  const [previewError, setPreviewError] = useState('')
  const [memories, setMemories] = useState<any[]>([])
  const [notice, setNotice] = useState('')
  const [selectedNodeIds, setSelectedNodeIds] = useState<string[]>([])
  const [sourceQuery, setSourceQuery] = useState('')
  const [saveState, setSaveState] = useState<CanvasSaveStatus>('idle')
  const historyRef = useRef<{ past: string[]; future: string[] }>({ past: [], future: [] })
  const lastSavedRef = useRef('')
  const graphRef = useRef<{ nodes: Node[]; edges: Edge[] }>({ nodes: [], edges: [] })
  const canvasRef = useRef<any>(undefined)
  const saveTimerRef = useRef<number | undefined>(undefined)
  const savingRef = useRef(false)
  const saveStateRef = useRef<CanvasSaveStatus>('idle')
  const saveFnRef = useRef<(() => Promise<any>) | undefined>(undefined)
  const savePromiseRef = useRef<Promise<any> | null>(null)
  const tasksLoadedRef = useRef(false)
  const ingestingRef = useRef(false)
  const loadPromiseRef = useRef<Promise<void> | null>(null)

  useEffect(() => {
    api.tasks().then((rows) => {
      setTasks(rows)
      tasksLoadedRef.current = true
    }).catch(console.error)
  }, [])
  const task = useMemo(() => tasks.find((item) => item.id === taskId), [tasks, taskId])

  graphRef.current = { nodes, edges }
  canvasRef.current = canvas
  saveStateRef.current = saveState
  saveFnRef.current = save

  const currentSignature = useMemo(() => graphSignature(nodes, edges), [nodes, edges])
  const previewRequest = useMemo(() => ({
    task_id: taskId,
    canvas_id: canvas?.id,
    canvas_revision: canvas?.current_revision,
    output_node_id: outputNodeId || null,
    target_agent: targetAgent || null,
    model: model || null,
    purpose,
    budget_tokens: budget,
    strict,
    use_llm: useLlm,
  }), [taskId, canvas?.id, canvas?.current_revision, outputNodeId, targetAgent, model, purpose, budget, strict, useLlm])
  const hasUnsavedChanges = Boolean(canvas && lastSavedRef.current && currentSignature !== lastSavedRef.current)
  const previewStale = Boolean(
    preview && (
      previewSignature !== JSON.stringify(previewRequest) ||
      previewGraphSignature !== currentSignature ||
      hasUnsavedChanges ||
      ['dirty', 'saving', 'error', 'conflict'].includes(saveState)
    )
  )

  async function loadCanvases(nextTaskId = taskId) {
    if (!nextTaskId) return
    const rows = await api.canvases(nextTaskId)
    setCanvases(rows)
    if (!canvasRef.current && rows[0]) await openCanvas(rows[0].id)
  }

  useEffect(() => {
    setCanvas(undefined)
    setPreview(undefined)
    setPreviewSignature('')
    setPreviewGraphSignature('')
    setPreviewError('')
    setInspectedId(null)
    lastSavedRef.current = ''
    setSaveState('idle')
    canvasRef.current = undefined
    if (!taskId) return
    loadPromiseRef.current = loadCanvases(taskId).catch(console.error).finally(() => { loadPromiseRef.current = null })
    api.memories({ task_id: taskId, state: 'confirmed' }).then((result) => setMemories(result.items ?? [])).catch(console.error)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId])

  async function openCanvas(id: string) {
    const row = await api.canvas(id)
    const flow = toFlow(row.graph)
    setCanvas(row)
    canvasRef.current = row
    setNodes(flow.nodes)
    setEdges(flow.edges)
    graphRef.current = flow
    const output = flow.nodes.find((node) => node.data.nodeType === 'context')
    setOutputNodeId(output?.id ?? '')
    setPreview(undefined)
    setPreviewSignature('')
    setPreviewGraphSignature('')
    setPreviewError('')
    setInspectedId(null)
    historyRef.current = { past: [], future: [] }
    lastSavedRef.current = graphSignature(flow.nodes, flow.edges)
    setSaveState('saved')
    return { canvas: row, nodes: flow.nodes, edges: flow.edges }
  }

  async function createCanvas(title?: string) {
    if (!taskId) return
    const name = title ?? (prompt('画布标题', '交接画布') || '交接画布')
    const outputId = `out-${Date.now()}`
    const graph = {
      nodes: [{ id: outputId, type: 'context', label: '开发续接', data: {}, position: { x: 420, y: 80 } }],
      edges: [],
      viewport: {},
    }
    const created = await api.createCanvas({ task_id: taskId, title: name, graph })
    await loadCanvases(taskId)
    await openCanvas(created.id)
    return created
  }

  async function guardDirtySwitch(action: () => void) {
    const dirty = hasUnsavedChanges || ['dirty', 'saving', 'error', 'conflict'].includes(saveState)
    if (dirty) {
      if (saveState === 'conflict' || saveState === 'error') {
        if (!confirm('画布有未保存的修改且未能自动保存，确定放弃并继续吗？')) return
      } else {
        try {
          await save()
        } catch {
          if (!confirm('画布有未保存的修改且未能自动保存，确定放弃并继续吗？')) return
        }
      }
    }
    action()
  }

  const snapshotGraph = useCallback(() => JSON.stringify({ nodes, edges }), [nodes, edges])
  const recordHistory = useCallback(() => {
    historyRef.current.past.push(snapshotGraph())
    if (historyRef.current.past.length > 100) historyRef.current.past.shift()
    historyRef.current.future = []
  }, [snapshotGraph])
  const restoreSnapshot = useCallback((snapshot: string) => {
    const parsed = JSON.parse(snapshot)
    setNodes(parsed.nodes ?? [])
    setEdges(parsed.edges ?? [])
  }, [])
  const undo = useCallback(() => {
    const previous = historyRef.current.past.pop()
    if (!previous) return
    historyRef.current.future.push(snapshotGraph())
    restoreSnapshot(previous)
  }, [restoreSnapshot, snapshotGraph])
  const redo = useCallback(() => {
    const next = historyRef.current.future.pop()
    if (!next) return
    historyRef.current.past.push(snapshotGraph())
    restoreSnapshot(next)
  }, [restoreSnapshot, snapshotGraph])

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null
      if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault()
        if (event.shiftKey) redo()
        else undo()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [undo, redo])

  const onNodesChange = useCallback((changes: NodeChange[]) => {
    setNodes((current) => applyNodeChanges(changes, current))
  }, [])
  const onEdgesChange = useCallback((changes: EdgeChange[]) => {
    setEdges((current) => applyEdgeChanges(changes, current))
  }, [])
  const onConnect = useCallback((connection: Connection) => {
    recordHistory()
    setEdges((current) => addEdge({ ...connection, id: `e-${connection.source}-${connection.target}-${Date.now()}`, label: 'include', data: { edgeType: 'include', pinned: false } }, current))
  }, [recordHistory])

  // ---- autosave -----------------------------------------------------------
  const doSave = useCallback(async () => {
    const current = canvasRef.current
    if (!current) return
    const { nodes: liveNodes, edges: liveEdges } = graphRef.current
    const saved = await api.saveCanvas(current.id, {
      base_revision: current.current_revision,
      title: current.title,
      nodes: businessNodes(liveNodes),
      edges: businessEdges(liveEdges),
      viewport: {},
    })
    canvasRef.current = saved
    lastSavedRef.current = graphSignature(liveNodes, liveEdges)
    setCanvas(saved)
    setSaveState('saved')
    setNotice(`已自动保存 revision ${saved.current_revision}`)
    return saved
  }, [])

  const autosave = useCallback(async () => {
    if (!canvasRef.current) return
    try {
      await save()
    } catch {
      // saveState/notice already updated by save()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!canvas) return
    if (currentSignature === lastSavedRef.current) return
    setSaveState((state) => (state === 'conflict' || state === 'error' ? state : 'dirty'))
    window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => { void autosave() }, 1500)
    return () => window.clearTimeout(saveTimerRef.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentSignature, canvas?.id])

  useEffect(() => {
    if (!['dirty', 'saving', 'error', 'conflict'].includes(saveState)) return
    const handler = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [saveState])

  useEffect(() => {
    onSaveStateChange?.(saveState)
  }, [saveState, onSaveStateChange])
  useEffect(() => () => onSaveStateChange?.('idle'), [onSaveStateChange])

  useEffect(() => {
    onRegisterGuard?.({
      isDirty: () =>
        Boolean(
          canvasRef.current &&
          lastSavedRef.current &&
          graphSignature(graphRef.current.nodes, graphRef.current.edges) !== lastSavedRef.current
        ) || savingRef.current || ['dirty', 'saving', 'error', 'conflict'].includes(saveStateRef.current),
      getStatus: () =>
        canvasRef.current &&
        lastSavedRef.current &&
        graphSignature(graphRef.current.nodes, graphRef.current.edges) !== lastSavedRef.current &&
        saveStateRef.current === 'saved'
          ? 'dirty'
          : saveStateRef.current,
      saveNow: async () => {
        window.clearTimeout(saveTimerRef.current)
        try {
          await saveFnRef.current?.()
          return !canvasRef.current || graphSignature(graphRef.current.nodes, graphRef.current.edges) === lastSavedRef.current
        } catch {
          return false
        }
      },
    })
    return () => onRegisterGuard?.(null)
  }, [onRegisterGuard])

  async function save() {
    if (!canvasRef.current) return
    window.clearTimeout(saveTimerRef.current)
    while (savePromiseRef.current) {
      try {
        await savePromiseRef.current
      } catch {
        // the earlier save already recorded its error state
      }
    }
    if (lastSavedRef.current && graphSignature(graphRef.current.nodes, graphRef.current.edges) === lastSavedRef.current) {
      return canvasRef.current
    }
    savingRef.current = true
    setSaveState('saving')
    const promise = doSave()
    savePromiseRef.current = promise
    try {
      return await promise
    } catch (error) {
      if (isRevisionConflict(error)) {
        setSaveState('conflict')
        setNotice('画布已被其他窗口修改，本地修改尚未保存。')
      } else {
        setSaveState('error')
        setNotice(`保存失败：${parseApiError(error).message}`)
      }
      throw error
    } finally {
      savingRef.current = false
      savePromiseRef.current = null
    }
  }

  async function saveAsCopy() {
    const current = canvasRef.current
    if (!current || !taskId) return
    try {
      const created = await api.createCanvas({
        task_id: taskId,
        title: `${current.title ?? '画布'}（副本）`,
        graph: { nodes: businessNodes(graphRef.current.nodes), edges: businessEdges(graphRef.current.edges), viewport: {} },
      })
      await loadCanvases(taskId)
      await openCanvas(created.id)
      setNotice('已另存为新画布')
    } catch (error) {
      setNotice(`另存副本失败：${parseApiError(error).message}`)
    }
  }

  async function reloadCanvas() {
    const current = canvasRef.current
    if (!current) return
    await openCanvas(current.id)
  }

  // ---- pending handoff items (History / Memories → Canvas) -----------------
  const processPending = useCallback(async () => {
    const pending = peekCanvasItems()
    if (!pending.length) return
    if (!taskId) {
      const matched = pending.find((item) => item.task_id)?.task_id
        ?? tasks.find((entry) => (entry.sessions ?? []).some((session: any) => session.id === pending[0].session_id))?.id
      if (matched) {
        setTaskId(matched)
        return
      }
      if (tasksLoadedRef.current) {
        setNotice(`有 ${pending.length} 个待加入的来源节点，请先选择一个任务。`)
      }
      return
    }
    if (ingestingRef.current) return
    ingestingRef.current = true
    try {
      try {
        await loadPromiseRef.current
      } catch {
        // loadCanvases failures are already logged
      }
      if (!canvasRef.current || canvasRef.current.task_id !== taskId) {
        const rows = await api.canvases(taskId)
        if (canvasRef.current) {
          // another flow opened a canvas while we waited
        } else if (rows.length) {
          setCanvases(rows)
          await openCanvas(rows[0].id)
        } else {
          const outputId = `out-${Date.now()}`
          const created = await api.createCanvas({
            task_id: taskId,
            title: '画布',
            graph: {
              nodes: [{ id: outputId, type: 'context', label: '上下文输出', data: {}, position: { x: 460, y: 80 } }],
              edges: [],
              viewport: {},
            },
          })
          setCanvases(await api.canvases(taskId))
          await openCanvas(created.id)
        }
      }
      const items = consumeCanvasItems()
      if (!items.length) return
      recordHistory()
      const { nodes: liveNodes } = graphRef.current
      const output = liveNodes.find((node) => node.data.nodeType === 'context')
      const additions: Node[] = []
      const additionsEdges: Edge[] = []
      items.forEach((item, index) => {
        const id = `${item.kind}-${Date.now()}-${index}-${Math.floor(Math.random() * 1000)}`
        const position = { x: 60 + (index % 3) * 240, y: 200 + Math.floor(index / 3) * 140 }
        let nodeType = ''
        let payload: Record<string, unknown> = {}
        let label = item.label || item.kind
        if (item.kind === 'session') {
          nodeType = 'session'
          payload = { session_id: item.session_id, mode: 'snapshot' }
          label = item.label || 'session'
        } else if (item.kind === 'excerpt') {
          nodeType = 'excerpt'
          payload = { event_ids: item.event_ids ?? [] }
          if (item.session_id) payload.session_id = item.session_id
          if (item.ranges) payload.ranges = item.ranges
          label = item.label || `excerpt ${(item.event_ids ?? []).length}`
        } else if (item.kind === 'memory') {
          nodeType = 'memory'
          const memory = memories.find((entry) => entry.id === item.memory_id)
          payload = { memory_id: item.memory_id, revision: item.revision ?? memory?.current_revision ?? 1 }
          label = item.label || memory?.subject || 'memory'
        } else if (item.kind === 'artifact') {
          nodeType = 'artifact'
          payload = { artifact_id: item.artifact_id }
          label = item.label || 'artifact'
        }
        if (!nodeType) return
        additions.push({
          id,
          position,
          data: { label, nodeType, payload },
          type: nodeType === 'context' ? 'output' : 'default',
        })
        if (output) {
          additionsEdges.push({
            id: `e-${id}-${output.id}`,
            source: id,
            target: output.id,
            label: 'include',
            data: { edgeType: 'include', pinned: false },
          })
        }
      })
      if (!additions.length) return
      setNodes((current) => [...current, ...additions])
      if (additionsEdges.length) setEdges((current) => [...current, ...additionsEdges])
      setNotice(`已加入 ${additions.length} 个来源节点`)
    } finally {
      ingestingRef.current = false
    }
  }, [taskId, tasks, memories, recordHistory])

  useEffect(() => {
    function onPending() {
      void processPending()
    }
    window.addEventListener('amh:canvas-items', onPending)
    onPending()
    return () => window.removeEventListener('amh:canvas-items', onPending)
  }, [processPending])

  // ---- node / edge editing -----------------------------------------------
  function addNode(type: string, refId?: string, position?: { x: number; y: number }) {
    recordHistory()
    const id = `${type}-${Date.now()}-${Math.floor(Math.random() * 1000)}`
    let payload: Record<string, unknown> = {}
    let label = type
    if (type === 'session') {
      payload = { session_id: refId, mode: 'snapshot' }
      label = task?.sessions?.find((item: any) => item.id === refId)?.title || 'session'
    } else if (type === 'memory') {
      const memory = memories.find((item) => item.id === refId)
      payload = { memory_id: refId, revision: memory?.current_revision ?? 1 }
      label = memory?.subject || 'memory'
    } else if (type === 'note') {
      const text = prompt('本次交接补充说明（不会自动写入长期记忆）') || ''
      if (!text.trim()) return
      payload = { text }
      label = text.slice(0, 32)
    } else if (type === 'excerpt') {
      const input = prompt('输入事件 ID（多个用逗号分隔）') || ''
      const ids = input.split(',').map((item) => item.trim()).filter(Boolean)
      if (!ids.length) return
      payload = { event_ids: ids }
      label = `excerpt ${ids.length}`
    } else if (type === 'context') {
      label = prompt('输出名称', '测试复现') || 'context output'
    }
    const node: Node = {
      id,
      position: position ?? { x: 80 + nodes.length * 24, y: 80 + nodes.length * 28 },
      data: { label, nodeType: type, payload },
      type: type === 'context' ? 'output' : 'default',
    }
    setNodes((current) => [...current, node])
  }

  function onDrop(event: ReactDragEvent<HTMLDivElement>) {
    event.preventDefault()
    const kind = event.dataTransfer.getData('application/amh-source')
    const refId = event.dataTransfer.getData('text/plain')
    if (!kind || !refId) return
    const position = screenToFlowPosition({ x: event.clientX, y: event.clientY })
    addNode(kind, refId, position)
  }

  function mergeSelection() {
    const sources = nodes.filter((node) => selectedNodeIds.includes(node.id) && node.data.nodeType !== 'context')
    if (!sources.length) return alert('请先选择一个或多个来源节点')
    recordHistory()
    const id = `out-${Date.now()}`
    const output: Node = {
      id,
      position: { x: Math.max(...sources.map((node) => node.position.x)) + 260, y: sources[0].position.y },
      data: { label: '合并上下文', nodeType: 'context', payload: {} },
      type: 'output',
    }
    const createdEdges = sources.map((node, index) => ({
      id: `e-${node.id}-${id}-${index}-${Date.now()}`,
      source: node.id,
      target: id,
      label: 'include',
      data: { edgeType: 'include', pinned: false },
    }))
    setNodes((current) => [...current, output])
    setEdges((current) => [...current, ...createdEdges])
    setOutputNodeId(id)
  }

  function renameNode(node: Node) {
    const label = prompt('节点名称', String(node.data.label ?? node.id))
    if (!label) return
    recordHistory()
    setNodes((current) => current.map((item) => item.id === node.id ? { ...item, data: { ...item.data, label } } : item))
  }

  function removeNode(node: Node) {
    recordHistory()
    setNodes((current) => current.filter((item) => item.id !== node.id))
    setEdges((current) => current.filter((edge) => edge.source !== node.id && edge.target !== node.id))
    if (selectedNode?.id === node.id) setInspectedId(null)
  }

  function locateSource(node: Node) {
    const payload = node.data.payload ?? {}
    const sessionId = payload.session_id
    if (!sessionId) return
    try {
      localStorage.setItem('amh:history-focus', JSON.stringify({ session_id: sessionId, event_ids: payload.event_ids ?? [] }))
    } catch {
      // storage unavailable
    }
    navigateTo('History')
  }

  function updateSelectedEdge(patch: Record<string, unknown>) {
    if (!selectedEdge) return
    recordHistory()
    setEdges((current) => current.map((edge) => edge.id === selectedEdge.id ? {
      ...edge,
      label: `${patch.edgeType ?? edge.data?.edgeType}${(patch.pinned ?? edge.data?.pinned) ? ' · pinned' : ''}`,
      data: { ...edge.data, ...patch },
      animated: (patch.edgeType ?? edge.data?.edgeType) === 'exclude',
    } : edge))
    setSelectedEdge(null)
  }

  async function previewOutput() {
    if (!canvasRef.current || !outputNodeId) return
    setPreviewError('')
    try {
      const saved = await save()
      const savedGraphSig = graphSignature(graphRef.current.nodes, graphRef.current.edges)
      const body = { ...previewRequest, canvas_revision: saved?.current_revision ?? canvasRef.current?.current_revision }
      const result = await api.previewContext(body)
      setPreview(result)
      setPreviewSignature(JSON.stringify(body))
      setPreviewGraphSignature(savedGraphSig)
    } catch (error) {
      setPreview(undefined)
      setPreviewSignature('')
      setPreviewGraphSignature('')
      const parsed = parseApiError(error)
      if (parsed.code === 'BUDGET_TOO_SMALL') {
        const minimum = parsed.details?.minimum_required_tokens
        const overflow = Array.isArray(parsed.details?.overflow_nodes) ? parsed.details.overflow_nodes.join(', ') : ''
        setPreviewError(`预算不足：至少需要 ${minimum ?? '？'} tokens${overflow ? `，固定项：${overflow}` : ''}。请提高预算或取消固定/排除部分来源。`)
      } else {
        setPreviewError(`${parsed.code}: ${parsed.message}`)
      }
    }
  }

  async function commitPreview() {
    if (!preview || previewStale) return
    try {
      await api.commitContext({
        preview_id: preview.preview_id,
        input_hash: preview.input_hash,
        content_hash: preview.content_hash,
        request_id: `desktop-${preview.preview_id}`,
      })
      setNotice('上下文快照已保存，可在 Handoffs 或 MCP 中读取。')
    } catch (error) {
      const parsed = parseApiError(error)
      setNotice(`保存快照失败：${parsed.code} ${parsed.message}`)
    }
  }

  const outputs = nodes.filter((node) => node.data.nodeType === 'context')
  const query = sourceQuery.trim().toLowerCase()
  const sourceSessions = (task?.sessions ?? []).filter((session: any) =>
    !query || `${session.title ?? ''} ${session.provider ?? ''} ${session.id}`.toLowerCase().includes(query))
  const sourceMemories = memories.filter((memory: any) =>
    !query || `${memory.subject ?? ''} ${memory.content ?? ''} ${memory.kind ?? ''}`.toLowerCase().includes(query))

  const saveLabel: Record<string, string> = {
    idle: '', dirty: '未保存的修改', saving: '保存中…', saved: '已保存', error: '保存失败', conflict: '版本冲突',
  }

  return (
    <div>
      <PageHeader
        eyebrow="Canvas Merge"
        title="交接画布"
        subtitle="以非破坏性方式选择会话、原文、记忆和备注，合并成可撤销、可追踪的上下文输出。"
        actions={<button onClick={() => void createCanvas()} disabled={!taskId}>新建画布</button>}
      />
      <div className="card filter-panel">
        <select value={taskId} onChange={(event) => { const next = event.target.value; if (next !== taskId) void guardDirtySwitch(() => setTaskId(next)) }}>
          <option value="">选择任务</option>
          {tasks.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select>
        <select value={canvas?.id ?? ''} onChange={(event) => { const next = event.target.value; if (next) void guardDirtySwitch(() => void openCanvas(next)) }}>
          <option value="">选择画布</option>
          {canvases.map((item) => <option key={item.id} value={item.id}>{item.title} · r{item.current_revision}</option>)}
        </select>
        <button className="secondary" disabled={!taskId} onClick={() => addNode('context')}>添加输出</button>
        <button className="secondary" disabled={!taskId} onClick={() => addNode('note')}>添加备注</button>
        <button className="secondary" disabled={!taskId} onClick={() => addNode('excerpt')}>添加事件选段</button>
        <button className="secondary" disabled={!canvas || !selectedNodeIds.length} onClick={mergeSelection}>合并为上下文</button>
        <button className="secondary" disabled={!canvas} onClick={undo}>撤销</button>
        <button className="secondary" disabled={!canvas} onClick={redo}>重做</button>
        <button onClick={() => void save().catch(() => {})} disabled={!canvas || saveState === 'saving'}>保存画布</button>
        <span className={`save-status ${saveState}`}>{saveLabel[saveState]}</span>
      </div>
      {notice && <div className="card muted">{notice}</div>}
      {saveState === 'conflict' && (
        <div className="conflict-banner">
          <strong>版本冲突</strong>
          <span className="muted">该画布已被其他窗口修改。可以另存副本保留本地修改，或放弃本地修改重新加载。</span>
          <button className="secondary" onClick={() => void saveAsCopy()}>另存副本</button>
          <button className="secondary" onClick={() => void reloadCanvas()}>放弃并重新加载</button>
          <button className="secondary" onClick={() => void autosave()}>重试保存</button>
        </div>
      )}
      {saveState === 'error' && (
        <div className="conflict-banner">
          <strong>保存失败</strong>
          <span className="muted">{notice}</span>
          <button className="secondary" onClick={() => void autosave()}>重试保存</button>
        </div>
      )}
      {!canvas && <EmptyState text="选择任务并创建或打开画布。" />}
      {canvas && (
        <div className="canvas-layout canvas-layout-sources">
          <div className="card canvas-sources">
            <h2>来源</h2>
            <input className="source-search" placeholder="搜索会话或记忆…" value={sourceQuery} onChange={(event) => setSourceQuery(event.target.value)} />
            <div className="source-list">
              {sourceSessions.map((session: any) => (
                <div className="source-item" key={session.id} draggable
                  onDragStart={(event) => { event.dataTransfer.setData('application/amh-source', 'session'); event.dataTransfer.setData('text/plain', session.id) }}>
                  <div className="source-item-main">
                    <strong>{session.title || session.id}</strong>
                    <span>{session.provider || 'agent'} · {session.status || ''}</span>
                  </div>
                  <button className="secondary" onClick={() => addNode('session', session.id)}>添加</button>
                </div>
              ))}
              {sourceMemories.map((memory: any) => (
                <div className="source-item" key={memory.id} draggable
                  onDragStart={(event) => { event.dataTransfer.setData('application/amh-source', 'memory'); event.dataTransfer.setData('text/plain', memory.id) }}>
                  <div className="source-item-main">
                    <strong>{memory.subject}</strong>
                    <span>{memory.kind} · r{memory.current_revision} · {memory.state}</span>
                  </div>
                  <button className="secondary" onClick={() => addNode('memory', memory.id)}>添加</button>
                </div>
              ))}
              {!sourceSessions.length && !sourceMemories.length && <p className="muted">没有匹配的来源。</p>}
            </div>
          </div>
          <div className="card canvas-card" onDrop={onDrop} onDragOver={(event) => event.preventDefault()}>
            <ReactFlow
              nodes={nodes}
              edges={edges}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onEdgeClick={(_event, edge) => setSelectedEdge(edge)}
              onNodeClick={(_event, node) => setInspectedId(node.id)}
              onPaneClick={() => setInspectedId(null)}
              onSelectionChange={({ nodes: selectedNodes }) => setSelectedNodeIds((selectedNodes ?? []).map((node) => node.id))}
              onNodeDragStart={() => recordHistory()}
              onNodesDelete={() => recordHistory()}
              onEdgesDelete={() => recordHistory()}
              onNodeDoubleClick={(_event, node) => renameNode(node)}
              deleteKeyCode={['Backspace', 'Delete']}
              fitView
            >
              <Background />
              <Controls />
            </ReactFlow>
          </div>
          <div className="card canvas-side">
            <h2>输出与预览</h2>
            {selectedNode && (
              <div className="node-inspector">
                <strong>{String(selectedNode.data.label ?? selectedNode.id)}</strong>
                <span className="muted">{String(selectedNode.data.nodeType)} · {selectedNode.id}</span>
                {selectedNode.data.nodeType === 'session' ? (
                  <label>会话范围
                    <select value={selectedNode.data.payload.mode ?? 'snapshot'} onChange={event => {
                      const mode = event.target.value
                      recordHistory()
                      setNodes(current => current.map(node => {
                        if (node.id !== selectedNode.id) return node
                        const payload = { ...node.data.payload, mode }
                        delete payload.event_ids
                        return { ...node, data: { ...node.data, payload } }
                      }))
                    }}>
                      <option value="snapshot">快照 · 保存时固定消息范围</option>
                      <option value="live">实时 · 包含后续消息</option>
                    </select>
                    {!selectedNode.data.payload.mode && !selectedNode.data.payload.event_ids &&
                      <small>旧版本当前实时读取，下次保存时固定范围。</small>}
                  </label>
                ) : <code>{JSON.stringify(selectedNode.data.payload ?? {})}</code>}
                <div className="toolbar">
                  <button className="secondary" onClick={() => renameNode(selectedNode)}>重命名</button>
                  <button className="secondary" onClick={() => removeNode(selectedNode)}>删除节点</button>
                  {selectedNode.data.payload?.session_id && (
                    <button className="secondary" onClick={() => locateSource(selectedNode)}>在历史中定位</button>
                  )}
                </div>
              </div>
            )}
            {selectedEdge && (
              <div className="edge-editor">
                <strong>边：{selectedEdge.source} → {selectedEdge.target}</strong>
                <div className="toolbar">
                  <button className="secondary" onClick={() => updateSelectedEdge({ edgeType: 'include' })}>纳入</button>
                  <button className="secondary" onClick={() => updateSelectedEdge({ edgeType: 'reference' })}>仅出处</button>
                  <button className="secondary" onClick={() => updateSelectedEdge({ edgeType: 'exclude' })}>排除</button>
                  <button className="secondary" onClick={() => updateSelectedEdge({ pinned: !selectedEdge.data?.pinned })}>固定/取消</button>
                </div>
              </div>
            )}
            <select value={outputNodeId} onChange={(event) => setOutputNodeId(event.target.value)}>
              <option value="">选择输出节点</option>
              {outputs.map((node) => <option key={node.id} value={node.id}>{node.data.label}</option>)}
            </select>
            <div className="inline-form">
              <input type="number" value={budget} onChange={(event) => setBudget(Number(event.target.value))} title="预算 tokens" />
              <select value={purpose} onChange={(event) => setPurpose(event.target.value)}>
                {PURPOSES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </select>
            </div>
            <div className="inline-form">
              <input placeholder="目标 Agent（可选）" value={targetAgent} onChange={(event) => setTargetAgent(event.target.value)} />
              <input placeholder="模型（可选，如 gpt-4o）" value={model} onChange={(event) => setModel(event.target.value)} />
            </div>
            <label className="check-row"><input type="checkbox" checked={strict} onChange={(event) => setStrict(event.target.checked)} /> 严格预算模式</label>
            <label className="check-row"><input type="checkbox" checked={useLlm} onChange={(event) => setUseLlm(event.target.checked)} /> 允许本次远程压缩（需项目授权，失败回退本地）</label>
            <button onClick={previewOutput} disabled={!outputNodeId}>生成预算预览</button>
            {previewError && <div className="card muted">{previewError}</div>}
            {previewStale && <div className="preview-stale">生成选项或画布已变更，请重新生成预览后再保存快照。</div>}
            {preview && (
              <>
                <div className="muted">
                  Token：{preview.budget?.actual_tokens}/{preview.budget?.effective_tokens} · {preview.budget?.counter}
                  {preview.budget?.estimated ? '（估算）' : ''} · evidence {preview.evidence?.length ?? 0} · omitted {preview.omitted?.length ?? 0}
                </div>
                {preview.generation?.use_llm && <div className="muted">已使用远程压缩{preview.generation?.local_fallback ? '（部分回退本地）' : ''}</div>}
                {(preview.warnings ?? []).length > 0 && (
                  <div className="muted">{preview.warnings.slice(0, 5).map((warning: string, index: number) => <div key={index}>⚠ {warning}</div>)}</div>
                )}
                <pre className="markdown canvas-preview">{preview.text}</pre>
                <button onClick={commitPreview} disabled={previewStale}>按预览原文保存快照</button>
              </>
            )}
            {!preview && <p className="muted">默认使用本地确定性合并；勾选远程压缩时也必须有项目授权，失败会回退本地。保存时复查来源和正文哈希，不会再次改写。</p>}
          </div>
        </div>
      )}
    </div>
  )
}

export function Canvas(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <CanvasInner {...props} />
    </ReactFlowProvider>
  )
}
