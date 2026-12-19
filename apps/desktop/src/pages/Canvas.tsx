import { HarnessButton, memoryMessage } from '../components/Harness'
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent as ReactDragEvent } from 'react'
import ReactFlow, {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  MiniMap,
  Panel,
  ReactFlowProvider,
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  useReactFlow,
  useNodesInitialized,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
} from 'reactflow'
import 'reactflow/dist/style.css'
import { api } from '../api/client'
import type { CanvasNavigationGuard, CanvasSaveStatus } from '../App'
import { CANVAS_NODE_TYPES, type CanvasNodeData } from '../components/CanvasNodes'
import { EmptyState } from '../components/Layout'
import { ProviderBadge } from '../components/ProviderBadge'
import { navigateTo } from '../navigation'
import { formatDateTime } from '../utils'
import { LAST_CANVAS, MEMORY_RUN, clearCanvasItems, peekCanvasItems } from '../utils/canvasHandoff'

type EdgeKind = 'include' | 'reference' | 'exclude'
type LeftTab = 'sessions' | 'memories' | 'tools'
type RightTab = 'preview' | 'properties'

const EDGE_LABELS: Record<EdgeKind, string> = {
  include: '纳入',
  reference: '仅出处',
  exclude: '排除',
}

function styledEdge(edge: {
  id: string
  source: string
  target: string
  edgeType: EdgeKind
  pinned: boolean
}): Edge {
  const color =
    edge.edgeType === 'exclude'
      ? '#f43f5e'
      : edge.edgeType === 'reference'
        ? '#64748b'
        : edge.pinned
          ? '#f59e0b'
          : '#3b82f6'
  return {
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: 'smoothstep',
    animated: edge.edgeType === 'exclude',
    label: `${EDGE_LABELS[edge.edgeType] ?? edge.edgeType}${edge.pinned ? ' · 固定' : ''}`,
    data: { edgeType: edge.edgeType, pinned: edge.pinned },
    style: {
      stroke: color,
      strokeWidth: edge.pinned ? 2.5 : 1.8,
      strokeDasharray: edge.edgeType === 'exclude' ? '6 4' : edge.edgeType === 'reference' ? '3 3' : undefined,
    },
    markerEnd: { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
  }
}

function businessNodes(nodes: Node<CanvasNodeData>[]) {
  return nodes.map((node) => ({
    id: node.id,
    type: node.data.nodeType,
    label: node.data.label,
    data: node.data.payload ?? {},
    position: { x: Math.round(node.position.x), y: Math.round(node.position.y) },
  }))
}

function businessEdges(edges: Edge[]) {
  return edges.map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: (edge.data?.edgeType ?? 'include') as EdgeKind,
    pinned: Boolean(edge.data?.pinned),
  }))
}

function graphSignature(nodes: Node<CanvasNodeData>[], edges: Edge[]) {
  return JSON.stringify({ nodes: businessNodes(nodes), edges: businessEdges(edges) })
}

function hasDanglingNodes(nodes: Node<CanvasNodeData>[], edges: Edge[]): string[] {
  const outputs = nodes.filter((n) => n.data.nodeType === 'context').map((n) => n.id)
  const incoming = new Map<string, string[]>()
  for (const e of edges) {
    const list = incoming.get(e.target) ?? []
    list.push(e.source)
    incoming.set(e.target, list)
  }
  const reachable = new Set<string>(outputs)
  const stack = [...outputs]
  while (stack.length) {
    const cur = stack.pop()!
    for (const src of incoming.get(cur) ?? []) {
      if (!reachable.has(src)) {
        reachable.add(src)
        stack.push(src)
      }
    }
  }
  return nodes.filter((n) => n.data.nodeType !== 'context' && !reachable.has(n.id)).map((n) => n.id)
}

function toFlow(graph: any): { nodes: Node<CanvasNodeData>[]; edges: Edge[] } {
  const nodes: Node<CanvasNodeData>[] = (graph?.nodes ?? []).map((node: any, index: number) => ({
    id: node.id,
    type: 'amhNode',
    position: {
      x: Number.isFinite(node.position?.x) ? node.position.x : (node.type === 'context' ? 460 : 40),
      y: Number.isFinite(node.position?.y) ? node.position.y : index * 110,
    },
    data: {
      label: node.label || `${node.type}:${node.id}`,
      nodeType: node.type,
      payload: node.data ?? {},
    },
  }))
  const edges: Edge[] = (graph?.edges ?? []).map((edge: any, index: number) =>
    styledEdge({
      id: edge.id || `e-${edge.source}-${edge.target}-${index}`,
      source: edge.source,
      target: edge.target,
      edgeType: (edge.type ?? 'include') as EdgeKind,
      pinned: Boolean(edge.pinned),
    }),
  )
  return { nodes, edges }
}

function isRevisionConflict(error: unknown): boolean {
  return String((error as Error)?.message ?? error).includes('REVISION_CONFLICT')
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

// Fit after React Flow has measured the nodes. Never refit while dragging.
function FitCanvas({ version }: { version: number }) {
  const measured = useNodesInitialized()
  const { fitView } = useReactFlow()
  useEffect(() => {
    if (!measured) return
    const frame = requestAnimationFrame(() => fitView({ padding: 0.1, maxZoom: 1 }))
    return () => cancelAnimationFrame(frame)
  }, [fitView, measured, version])
  return null
}

function freePosition(nodes: Node<CanvasNodeData>[], output: boolean) {
  const point = { x: output ? 380 : 40, y: output ? 120 : 40 }
  while (nodes.some((n) => Math.abs(n.position.x - point.x) < 240 && Math.abs(n.position.y - point.y) < 100)) {
    point.y += 110
  }
  return point
}

function CanvasInner({ onRegisterGuard, onSaveStateChange }: CanvasProps) {
  const { screenToFlowPosition } = useReactFlow()
  const [fitVersion, setFitVersion] = useState(0)
  const stage = useRef<HTMLDivElement>(null)
  const refit = useCallback(() => setFitVersion((v) => v + 1), [])
  const [editor, setEditor] = useState<{ title: string; value: string; long?: boolean; sessions?: string[]; submit: (text: string, objective: string, link: boolean) => void }>()
  const [working, setWorking] = useState('')
  const [runId, setRunId] = useState('')
  const [filters, setFilters] = useState(false)
  const [sourcesOpen, setSourcesOpen] = useState(true)
  const editorRef = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (!editor) return
    editorRef.current?.showModal()
    editorRef.current?.querySelector<HTMLInputElement | HTMLTextAreaElement>('input, textarea')?.select()
  }, [editor])
  const [projects, setProjects] = useState<any[]>([])
  const [tasks, setTasks] = useState<any[]>([])
  const [projectFilter, setProjectFilter] = useState('')
  const [onlyUnassociated, setOnlyUnassociated] = useState(false)
  const [canvasQuery, setCanvasQuery] = useState('')
  const [onlyAssociatedTaskSources, setOnlyAssociatedTaskSources] = useState(false)
  const [showAllSessions, setShowAllSessions] = useState(false)
  const [leftTab, setLeftTab] = useState<LeftTab>('sessions')
  const [rightTab, setRightTab] = useState<RightTab>('preview')

  const [canvases, setCanvases] = useState<any[]>([])
  const [canvas, setCanvas] = useState<any>()
  const [nodes, setNodes] = useState<Node<CanvasNodeData>[]>([])
  const [edges, setEdges] = useState<Edge[]>([])
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null)
  const [inspectedId, setInspectedId] = useState<string | null>(null)
  const [selectedNodeIds, setSelectedNodeIds] = useState<string[]>([])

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

  const [sessions, setSessions] = useState<any[]>([])
  const [memories, setMemories] = useState<any[]>([])
  const [memoryPreview, setMemoryPreview] = useState<any[] | null>(null)
  const [notice, setNotice] = useState('')
  const [sourceQuery, setSourceQuery] = useState('')
  const [saveState, setSaveState] = useState<CanvasSaveStatus>('idle')
  const [dirtyVersion, setDirtyVersion] = useState(0)
  const [pendingToClearOnSave, setPendingToClearOnSave] = useState(false)

  const historyRef = useRef<{ past: string[]; future: string[] }>({ past: [], future: [] })
  const lastSavedRef = useRef('')
  const graphRef = useRef<{ nodes: Node<CanvasNodeData>[]; edges: Edge[] }>({ nodes: [], edges: [] })
  const canvasRef = useRef<any>(undefined)
  const saveTimerRef = useRef<number | undefined>(undefined)
  const savingRef = useRef(false)
  const isDraggingRef = useRef(false)
  const saveStateRef = useRef<CanvasSaveStatus>('idle')
  const saveFnRef = useRef<(() => Promise<any>) | undefined>(undefined)
  const savePromiseRef = useRef<Promise<any> | null>(null)
  const ingestingRef = useRef(false)

  const selectedNode = useMemo(() => nodes.find((n) => n.id === inspectedId) ?? null, [nodes, inspectedId])
  const selectedEdge = useMemo(() => edges.find((e) => e.id === selectedEdgeId) ?? null, [edges, selectedEdgeId])
  useEffect(() => {
    if (!stage.current) return
    const observer = new ResizeObserver(refit)
    observer.observe(stage.current)
    return () => observer.disconnect()
  }, [canvas?.id, refit])
  const activeTaskId = canvas?.task_id ?? ''
  const activeProjectId = canvas?.project_id ?? ''
  const task = useMemo(() => tasks.find((item) => item.id === activeTaskId), [tasks, activeTaskId])
  const projectMap = useMemo(() => new Map(projects.map((p) => [p.id, p.name])), [projects])

  graphRef.current = { nodes, edges }
  canvasRef.current = canvas
  saveStateRef.current = saveState
  saveFnRef.current = save

  useEffect(() => {
    api.projects().then(setProjects).catch(console.error)
    api.tasks().then(setTasks).catch(console.error)
  }, [])

  const loadCanvases = useCallback(async () => {
    const page = await api.canvasesPage({
      project_id: projectFilter || undefined,
      unassociated: onlyUnassociated || undefined,
      q: canvasQuery.trim() || undefined,
      limit: 50,
    })
    const rows = page?.items ?? []
    setCanvases(rows)
    return rows
  }, [projectFilter, onlyUnassociated, canvasQuery])

  useEffect(() => {
    loadCanvases().catch(console.error)
  }, [loadCanvases])

  useEffect(() => {
    const filterProject = showAllSessions ? '' : (activeProjectId || projectFilter || '')
    const sessionParams: Record<string, string> = { limit: '500' }
    if (filterProject) sessionParams.project_id = filterProject
    api.sessions(sessionParams).then(setSessions).catch(() => setSessions([]))
    api.memories({
      project_id: filterProject || undefined,
      task_id: activeTaskId || undefined,
      state: 'confirmed',
      limit: 100,
    })
      .then((result) => setMemories(result.items ?? []))
      .catch(() => setMemories([]))
  }, [activeProjectId, activeTaskId, projectFilter, showAllSessions])

  const previewRequest = useMemo(() => ({
    task_id: activeTaskId || null,
    canvas_id: canvas?.id,
    canvas_revision: canvas?.current_revision,
    output_node_id: outputNodeId || null,
    target_agent: targetAgent || null,
    model: model || null,
    purpose,
    budget_tokens: budget,
    strict,
    use_llm: useLlm,
  }), [activeTaskId, canvas?.id, canvas?.current_revision, outputNodeId, targetAgent, model, purpose, budget, strict, useLlm])

  const danglingIds = useMemo(() => hasDanglingNodes(nodes, edges), [nodes, edges])

  const previewStale = Boolean(
    preview && (
      previewSignature !== JSON.stringify(previewRequest) ||
      previewGraphSignature !== lastSavedRef.current ||
      ['dirty', 'saving', 'error', 'conflict'].includes(saveState)
    ),
  )

  const markDirty = useCallback(() => {
    setDirtyVersion((v) => v + 1)
  }, [])

  const openCanvas = useCallback(async (id: string) => {
    const row = await api.canvas(id)
    sessionStorage.setItem(LAST_CANVAS, row.id)
    setRightTab('preview')
    setRunId('')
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
    setMemoryPreview(null)
    setInspectedId(null)
    setSelectedEdgeId(null)
    historyRef.current = { past: [], future: [] }
    lastSavedRef.current = graphSignature(flow.nodes, flow.edges)
    setSaveState('saved')
    refit()
    return { canvas: row, nodes: flow.nodes, edges: flow.edges }
  }, [refit])

  // Auto-open the most recent canvas on first load if none is open
  useEffect(() => {
    if (!canvasRef.current && canvases.length > 0 && peekCanvasItems().length === 0) {
      const last = sessionStorage.getItem(LAST_CANVAS)
      void openCanvas(canvases.find((c) => c.id === last)?.id ?? canvases[0].id)
    }
  }, [canvases, openCanvas])

  const createCanvas = useCallback(async (title?: string, opts?: { task_id?: string | null; project_id?: string | null }) => {
    const name = title ?? '未命名画布'
    const outputId = `out-${Date.now()}`
    const graph = {
      nodes: [{ id: outputId, type: 'context', label: '上下文输出', data: {}, position: { x: 380, y: 120 } }],
      edges: [],
      viewport: {},
    }
    const created = await api.createCanvas({
      task_id: opts?.task_id ?? null,
      project_id: opts?.project_id ?? (projectFilter || null),
      title: name,
      graph,
    })
    await loadCanvases()
    await openCanvas(created.id)
    setNotice('点击素材的 ＋ 自动连接到输出，也可直接拖入画布。')
    return created
  }, [projectFilter, loadCanvases, openCanvas])

  const snapshotGraph = useCallback(() => JSON.stringify({ nodes: graphRef.current.nodes, edges: graphRef.current.edges }), [])
  const recordHistory = useCallback(() => {
    historyRef.current.past.push(snapshotGraph())
    if (historyRef.current.past.length > 100) historyRef.current.past.shift()
    historyRef.current.future = []
  }, [snapshotGraph])

  const restoreSnapshot = useCallback((snapshot: string) => {
    const parsed = JSON.parse(snapshot)
    setNodes(parsed.nodes ?? [])
    setEdges(parsed.edges ?? [])
    markDirty()
  }, [markDirty])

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

  // ---- ReactFlow callbacks (drag-safe!) -----------------------------------
  const onNodesChange = useCallback((changes: NodeChange[]) => {
    setNodes((current) => applyNodeChanges(changes, current))
    if (!isDraggingRef.current && changes.some((c) => c.type === 'remove' || c.type === 'add')) {
      markDirty()
    }
  }, [markDirty])

  const onEdgesChange = useCallback((changes: EdgeChange[]) => {
    setEdges((current) => applyEdgeChanges(changes, current))
    if (changes.some((c) => c.type === 'remove' || c.type === 'add')) {
      markDirty()
    }
  }, [markDirty])

  const onConnect = useCallback((connection: Connection) => {
    if (!connection.source || !connection.target || connection.source === connection.target) return
    recordHistory()
    const edge = styledEdge({
      id: `e-${connection.source}-${connection.target}-${Date.now()}`,
      source: connection.source,
      target: connection.target,
      edgeType: 'include',
      pinned: false,
    })
    setEdges((current) => addEdge(edge, current))
    markDirty()
  }, [recordHistory, markDirty])

  // ---- Serialize graph saves and renames ---------------
  const doSave = useCallback(async (title?: string) => {
    const current = canvasRef.current
    if (!current) return
    const { nodes: liveNodes, edges: liveEdges } = graphRef.current
    const saved = await api.saveCanvas(current.id, {
      base_revision: current.current_revision,
      title: title ?? current.title,
      nodes: businessNodes(liveNodes),
      edges: businessEdges(liveEdges),
      viewport: {},
    })
    if (canvasRef.current?.id !== current.id) return
    canvasRef.current = saved
    lastSavedRef.current = graphSignature(liveNodes, liveEdges)
    setCanvas(saved)
    const changed = graphSignature(graphRef.current.nodes, graphRef.current.edges) !== lastSavedRef.current
    setSaveState(changed ? 'dirty' : 'saved')
    if (changed) markDirty()
    if (pendingToClearOnSave) {
      clearCanvasItems()
      setPendingToClearOnSave(false)
    }
    setNotice('')
    return saved
  }, [pendingToClearOnSave, markDirty])

  async function save(title?: string) {
    const id = canvasRef.current?.id
    if (!id) return
    window.clearTimeout(saveTimerRef.current)
    while (savePromiseRef.current) {
      try {
        await savePromiseRef.current
      } catch {
        // previous save recorded its error
      }
    }
    const { nodes: liveNodes, edges: liveEdges } = graphRef.current
    if (canvasRef.current?.id !== id) throw new Error('画布已切换')
    const sig = graphSignature(liveNodes, liveEdges)
    if ((title === undefined || title === canvasRef.current.title) && sig === lastSavedRef.current) {
      setSaveState('saved')
      return canvasRef.current
    }
    savingRef.current = true
    setSaveState('saving')
    const promise = doSave(title)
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

  useEffect(() => {
    if (!canvasRef.current || dirtyVersion === 0 || isDraggingRef.current) return
    const { nodes: liveNodes, edges: liveEdges } = graphRef.current
    if (graphSignature(liveNodes, liveEdges) === lastSavedRef.current) return
    setSaveState((state) => (state === 'conflict' ? state : 'dirty'))
    window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => {
      if (!isDraggingRef.current) void save().catch(() => {})
    }, 900)
    return () => window.clearTimeout(saveTimerRef.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dirtyVersion])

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
          graphSignature(graphRef.current.nodes, graphRef.current.edges) !== lastSavedRef.current,
        ) || savingRef.current || ['dirty', 'saving', 'error', 'conflict'].includes(saveStateRef.current),
      getStatus: () => saveStateRef.current,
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

  async function guardDirtySwitch(action: () => void) {
    if (['dirty', 'saving', 'error', 'conflict'].includes(saveState)) {
      if (saveState === 'conflict' || saveState === 'error') {
        if (!confirm('当前画布有未保存的修改，确定放弃并切换吗？')) return
      } else {
        try {
          await save()
        } catch {
          if (!confirm('当前画布未能自动保存，确定放弃并切换吗？')) return
        }
      }
    }
    action()
  }

  // ---- Auto-connect helper so adding/dropping NEVER causes 422 ------------
  const addNode = useCallback((
    type: CanvasNodeData['nodeType'],
    refId?: string,
    position?: { x: number; y: number },
    value?: string,
  ): void => {
    if (type === 'excerpt' && !refId) { navigateTo('History'); return }
    if ((type === 'note' || type === 'context') && !value) {
      setEditor({ title: type === 'note' ? '添加备注' : '新输出名称', long: type === 'note',
        value: type === 'note' ? '' : '交接输出', submit: (text) => addNode(type, refId, position, text) })
      return
    }
    recordHistory()
    const id = `${type}-${Date.now()}-${Math.floor(Math.random() * 1000)}`
    let payload: Record<string, unknown> = {}
    let label: string = type
    let badge: string | undefined

    if (type === 'session') {
      payload = { session_id: refId, mode: 'snapshot' }
      const matched = sessions.find((item) => item.id === refId) ?? task?.sessions?.find((item: any) => item.id === refId)
      label = matched?.title || refId || '会话'
      badge = matched?.provider
    } else if (type === 'memory') {
      const memory = memories.find((item) => item.id === refId)
      payload = { memory_id: refId, revision: memory?.current_revision ?? 1 }
      label = memory?.subject || '记忆'
      badge = memory?.kind
    } else if (type === 'note') {
      const text = value || ''
      if (!text.trim()) return
      payload = { text: text.trim() }
      label = text.trim().slice(0, 28)
    } else if (type === 'excerpt') {
      const input = refId || ''
      const ids = input.split(',').map((item) => item.trim()).filter(Boolean)
      if (!ids.length) return
      payload = { event_ids: ids }
      label = `事件选段 (${ids.length})`
    } else if (type === 'context') {
      label = value || '上下文输出'
    }

    const existingNodes = graphRef.current.nodes
    const pos = position ?? freePosition(existingNodes, type === 'context')

    const newNode: Node<CanvasNodeData> = {
      id,
      type: 'amhNode',
      position: pos,
      data: { label, nodeType: type, payload, badge },
    }

    const targetOutput =
      existingNodes.find((n) => n.id === outputNodeId && n.data.nodeType === 'context') ??
      existingNodes.find((n) => n.data.nodeType === 'context')

    const nextNodes = [...existingNodes, newNode]
    let nextEdges = [...graphRef.current.edges]

    if (type !== 'context') {
      let targetId = targetOutput?.id
      if (!targetId) {
        targetId = `out-${Date.now()}`
        nextNodes.push({
          id: targetId,
          type: 'amhNode',
          position: { x: 380, y: 120 },
          data: { label: '上下文输出', nodeType: 'context', payload: {} },
        })
        setOutputNodeId(targetId)
      }
      nextEdges = [
        ...nextEdges,
        styledEdge({
          id: `e-${id}-${targetId}-${Date.now()}`,
          source: id,
          target: targetId,
          edgeType: 'include',
          pinned: false,
        }),
      ]
    } else {
      setOutputNodeId(id)
    }

    setNodes(nextNodes)
    setEdges(nextEdges)
    setRightTab('preview')
    markDirty()
    if (!position) refit()
  }, [recordHistory, sessions, task, memories, outputNodeId, markDirty, refit])

  const onDrop = useCallback((event: ReactDragEvent<HTMLDivElement>) => {
    event.preventDefault()
    const kind = event.dataTransfer.getData('application/amh-source') as CanvasNodeData['nodeType']
    const refId = event.dataTransfer.getData('text/plain')
    if (!kind) return
    const rawPos = screenToFlowPosition({ x: event.clientX, y: event.clientY })
    const centered = { x: Math.round(rawPos.x - 110), y: Math.round(rawPos.y - 36) }
    addNode(kind, refId || undefined, centered)
  }, [screenToFlowPosition, addNode])

  const autoLayout = useCallback(() => {
    recordHistory()
    const current = graphRef.current.nodes
    const sources = current.filter((n) => n.data.nodeType !== 'context')
    const outputs = current.filter((n) => n.data.nodeType === 'context')
    const colHeight = 118
    const arranged: Node<CanvasNodeData>[] = [
      ...sources.map((n, i) => ({
        ...n,
        position: { x: 40 + Math.floor(i / 6) * 280, y: 40 + (i % 6) * colHeight },
      })),
      ...outputs.map((n, i) => ({
        ...n,
        position: { x: 420 + Math.max(0, Math.ceil(sources.length / 6) - 1) * 280, y: 80 + i * 160 },
      })),
    ]
    setNodes(arranged)
    markDirty()
    refit()
  }, [recordHistory, markDirty, refit])

  const mergeSelection = useCallback(() => {
    const sources = graphRef.current.nodes.filter((n) => selectedNodeIds.includes(n.id) && n.data.nodeType !== 'context')
    if (!sources.length) {
      setNotice('请先框选或点击选择至少一个来源节点')
      return
    }
    recordHistory()
    const id = `out-${Date.now()}`
    const output: Node<CanvasNodeData> = {
      id,
      type: 'amhNode',
      position: freePosition(graphRef.current.nodes, true),
      data: { label: '合并上下文', nodeType: 'context', payload: {} },
    }
    const createdEdges = sources.map((n, i) =>
      styledEdge({
        id: `e-${n.id}-${id}-${i}-${Date.now()}`,
        source: n.id,
        target: id,
        edgeType: 'include',
        pinned: false,
      }),
    )
    setNodes((cur) => [...cur, output])
    setEdges((cur) => [...cur, ...createdEdges])
    setOutputNodeId(id)
    setRightTab('preview')
    markDirty()
  }, [selectedNodeIds, recordHistory, markDirty])

  const renameNode = useCallback((node: Node<CanvasNodeData>) => {
    const note = node.data.nodeType === 'note'
    setEditor({ title: note ? '编辑备注' : '节点名称', long: note,
      value: note ? node.data.payload?.text : node.data.label,
      submit: (text) => {
        recordHistory()
        setNodes((cur) => cur.map((n) => n.id !== node.id ? n : { ...n, data: {
          ...n.data, label: note ? text.slice(0, 28) : text,
          payload: note ? { ...n.data.payload, text } : n.data.payload,
        }}))
        markDirty()
      },
    })
  }, [recordHistory, markDirty])

  const removeNode = useCallback((node: Node<CanvasNodeData>) => {
    recordHistory()
    setNodes((cur) => cur.filter((n) => n.id !== node.id))
    setEdges((cur) => cur.filter((e) => e.source !== node.id && e.target !== node.id))
    if (inspectedId === node.id) setInspectedId(null)
    markDirty()
  }, [recordHistory, inspectedId, markDirty])

  const updateSelectedEdge = useCallback((patch: { edgeType?: EdgeKind; pinned?: boolean }) => {
    if (!selectedEdgeId) return
    recordHistory()
    setEdges((cur) =>
      cur.map((e) => {
        if (e.id !== selectedEdgeId) return e
        return styledEdge({
          id: e.id,
          source: e.source,
          target: e.target,
          edgeType: patch.edgeType ?? (e.data?.edgeType ?? 'include'),
          pinned: patch.pinned ?? Boolean(e.data?.pinned),
        })
      }),
    )
    markDirty()
  }, [selectedEdgeId, recordHistory, markDirty])

  const deleteSelectedEdge = useCallback(() => {
    if (!selectedEdgeId) return
    recordHistory()
    setEdges((cur) => cur.filter((e) => e.id !== selectedEdgeId))
    setSelectedEdgeId(null)
    markDirty()
  }, [selectedEdgeId, recordHistory, markDirty])

  // ---- Pending items from SessionTrace ------------------------------------
  const processPending = useCallback(async () => {
    const pending = peekCanvasItems()
    if (!pending.length || ingestingRef.current || pendingToClearOnSave) return
    ingestingRef.current = true
    try {
      const first = pending[0]
      const targetMode = first.target_mode ?? 'current'
      if (targetMode === 'new') {
        await createCanvas(first.label ? `画布：${first.label.slice(0, 20)}` : '未命名画布', {
          project_id: first.project_id ?? null,
          task_id: null,
        })
      } else if (targetMode === 'existing' && first.target_canvas_id) {
        await openCanvas(first.target_canvas_id)
      } else if (!canvasRef.current) {
        await createCanvas('未命名画布', { project_id: first.project_id ?? null, task_id: null })
      }
      recordHistory()
      const { nodes: liveNodes } = graphRef.current
      let output = liveNodes.find((n) => n.data.nodeType === 'context')
      const additions: Node<CanvasNodeData>[] = []
      const additionsEdges: Edge[] = []
      if (!output) {
        const outId = `out-${Date.now()}`
        output = {
          id: outId,
          type: 'amhNode',
          position: { x: 380, y: 120 },
          data: { label: '上下文输出', nodeType: 'context', payload: {} },
        }
        additions.push(output)
        setOutputNodeId(outId)
      }
      pending.forEach((item, index) => {
        const id = `${item.kind}-${Date.now()}-${index}-${Math.floor(Math.random() * 1000)}`
        const pos = freePosition([...liveNodes, ...additions], false)
        let payload: Record<string, unknown> = {}
        let label = item.label || item.kind
        if (item.kind === 'session') {
          payload = { session_id: item.session_id, mode: 'snapshot' }
        } else if (item.kind === 'excerpt') {
          payload = { event_ids: item.event_ids ?? [] }
          if (item.session_id) payload.session_id = item.session_id
          if (item.ranges) payload.ranges = item.ranges
        } else if (item.kind === 'memory') {
          payload = { memory_id: item.memory_id, revision: item.revision ?? 1 }
        } else if (item.kind === 'artifact') {
          payload = { artifact_id: item.artifact_id }
        }
        additions.push({ id, type: 'amhNode', position: pos, data: { label, nodeType: item.kind, payload } })
        additionsEdges.push(
          styledEdge({ id: `e-${id}-${output!.id}`, source: id, target: output!.id, edgeType: 'include', pinned: false }),
        )
      })
      setPendingToClearOnSave(true)
      setNodes((cur) => [...cur, ...additions])
      setEdges((cur) => [...cur, ...additionsEdges])
      markDirty()
      setNotice(`已加入 ${pending.length} 个来源节点，正在保存…`)
      refit()
    } catch (error) {
      setNotice('添加失败，选材仍保留。' + parseApiError(error).message)
    } finally {
      ingestingRef.current = false
    }
  }, [createCanvas, openCanvas, recordHistory, markDirty, refit, pendingToClearOnSave])

  useEffect(() => {
    const onPending = () => void processPending()
    window.addEventListener('amh:canvas-items', onPending)
    onPending()
    return () => window.removeEventListener('amh:canvas-items', onPending)
  }, [processPending])

  // ---- Canvas operations --------------------------------------------------
  async function saveAsCopy() {
    const current = canvasRef.current
    if (!current) return
    try {
      const created = await api.createCanvas({
        task_id: current.task_id ?? null,
        project_id: current.project_id ?? null,
        title: `${current.title ?? '画布'}（副本）`,
        graph: { nodes: businessNodes(graphRef.current.nodes), edges: businessEdges(graphRef.current.edges), viewport: {} },
      })
      if (pendingToClearOnSave) {
        clearCanvasItems()
        setPendingToClearOnSave(false)
      }
      await loadCanvases()
      await openCanvas(created.id)
      setNotice('已另存为新画布')
    } catch (error) {
      setNotice(`另存副本失败：${parseApiError(error).message}`)
    }
  }

  async function renameCanvasTitle(next: string) {
    if (!canvasRef.current) return
    try {
      await save(next.trim())
      await loadCanvases()
    } catch (error) {
      setNotice(`重命名失败：${parseApiError(error).message}`)
    }
  }

  async function associateWithTask(targetTaskId: string) {
    if (!canvasRef.current) return
    try {
      const current = (await save()) ?? canvasRef.current
      const body = targetTaskId
        ? { base_revision: current.current_revision, task_id: targetTaskId, request_id: `assoc-${Date.now()}` }
        : { base_revision: current.current_revision, detach: true, request_id: `detach-${Date.now()}` }
      const res = await api.associateCanvas(current.id, body)
      await loadCanvases()
      await openCanvas(res.canvas.id)
      setNotice(targetTaskId ? '已关联任务' : '已解除任务关联')
    } catch (error) {
      const parsed = parseApiError(error)
      if (parsed.code === 'INVALID_REFS_ON_ASSOCIATION') {
        const current = canvasRef.current
        const refs = Array.isArray(parsed.details?.invalid_refs) ? parsed.details.invalid_refs : []
        const summary = refs.map((r: any) => `${r.node_id} (${r.reason})`).join('\n')
        if (current && confirm(`切换/解除任务会导致以下引用失效：\n${summary}\n\n确认移除这些失效引用并继续吗？`)) {
          const body = targetTaskId
            ? { base_revision: current.current_revision, task_id: targetTaskId, remove_invalid_refs: true, request_id: `assoc-rm-${Date.now()}` }
            : { base_revision: current.current_revision, detach: true, remove_invalid_refs: true, request_id: `detach-rm-${Date.now()}` }
          const res = await api.associateCanvas(current.id, body)
          await loadCanvases()
          await openCanvas(res.canvas.id)
          setNotice('已移除失效引用并更新关联')
        }
      } else {
        setNotice(`关联失败：${parsed.message}`)
      }
    }
  }

  function createAndAssociateTask() {
    if (!canvasRef.current) return
    const sessions = [...new Set(graphRef.current.nodes.map((n) => n.data?.payload?.session_id)
      .filter((id): id is string => Boolean(id)))]
    setEditor({ title: '新建并关联任务', value: canvasRef.current.title, sessions,
      submit: (title, objective, link) => void createTask(title, objective, link ? sessions : []) })
  }

  async function createTask(title: string, objective: string, linkSessions: string[]) {
    if (!canvasRef.current) return
    try {
      const current = (await save()) ?? canvasRef.current
      const res = await api.associateCanvas(current.id, {
        base_revision: current.current_revision,
        create_task: { title: title.trim(), objective: objective.trim() || null, project_id: current.project_id ?? null, session_ids: linkSessions },
        request_id: `create-task-${Date.now()}`,
      })
      api.tasks().then(setTasks).catch(console.error)
      await loadCanvases()
      await openCanvas(res.canvas.id)
      setNotice(`已创建并关联任务「${title.trim()}」`)
    } catch (error) {
      setNotice(`创建任务失败：${parseApiError(error).message}`)
    }
  }

  async function previewOutput() {
    if (!canvasRef.current || !outputNodeId) return
    setPreviewError('')
    setWorking('preview')
    try {
      const saved = await save()
      const body = { ...previewRequest, canvas_revision: saved?.current_revision ?? canvasRef.current?.current_revision }
      const result = await api.previewContext(body)
      if (canvasRef.current?.id !== body.canvas_id) return
      setPreview(result)
      setPreviewSignature(JSON.stringify(body))
      setPreviewGraphSignature(lastSavedRef.current)
    } catch (error) {
      setPreview(undefined)
      const parsed = parseApiError(error)
      if (parsed.code === 'BUDGET_TOO_SMALL') {
        const min = parsed.details?.minimum_required_tokens
        setPreviewError(`预算不足：至少需要 ${min ?? '？'} tokens，请提高预算或精简来源。`)
      } else {
        setPreviewError(`${parsed.code}: ${parsed.message}`)
      }
    } finally { setWorking('') }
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
      setNotice('已保存到交接记录，可以随时重新开启对话。')
    } catch (error) {
      setNotice(`保存快照失败：${parseApiError(error).message}`)
    }
  }

  async function extractMemoriesFromOutput() {
    const current = canvasRef.current
    if (!current || !outputNodeId) return
    setWorking('memory')
    try {
      const saved = await save()
      const rev = saved?.current_revision ?? current.current_revision
      const isDraft = !(saved ?? current).project_id && !(saved ?? current).task_id
      const res = await api.createMemoryRun({
        canvas_id: current.id,
        canvas_revision: rev,
        output_node_id: outputNodeId,
        mode: 'local',
        persist: !isDraft,
      })
      if (res.preview_only) {
        setMemoryPreview(res.candidates ?? [])
        setNotice(`草稿本地预览 ${res.candidates?.length ?? 0} 条候选记忆（归属项目后可入库）`)
      } else {
        setMemoryPreview(null)
        localStorage.setItem(MEMORY_RUN, JSON.stringify({ run_id: res.id, task_id: current.task_id }))
        if (canvasRef.current?.id !== current.id) return
        setRunId(res.id)
        setNotice('提取已开始，可到记忆页查看结果')
      }
    } catch (error) {
      setNotice(`提取记忆失败：${parseApiError(error).message}`)
    } finally { setWorking('') }
  }

  function locateSource(node: Node<CanvasNodeData>) {
    const sid = node.data.payload?.session_id
    if (!sid) return
    try {
      localStorage.setItem('amh:history-focus', JSON.stringify({ session_id: sid, event_ids: node.data.payload?.event_ids ?? [] }))
    } catch {
      // ignore
    }
    navigateTo('History')
  }

  const outputs = useMemo(() => nodes.filter((n) => n.data.nodeType === 'context'), [nodes])
  useEffect(() => {
    if (!outputs.some((n) => n.id === outputNodeId)) setOutputNodeId(outputs[0]?.id ?? '')
  }, [outputs, outputNodeId])
  useEffect(() => { setMemoryPreview(null) }, [outputNodeId, dirtyVersion])
  const query = sourceQuery.trim().toLowerCase()
  const baseSessions = onlyAssociatedTaskSources && task ? (task.sessions ?? []) : sessions
  const sourceSessions = useMemo(
    () =>
      baseSessions.filter(
        (s: any) => !query || `${s.title ?? ''} ${s.provider ?? ''} ${s.id}`.toLowerCase().includes(query),
      ),
    [baseSessions, query],
  )
  const sourceMemories = useMemo(
    () =>
      memories.filter((m: any) => {
        if (onlyAssociatedTaskSources && activeTaskId && m.scope === 'task' && m.scope_id !== activeTaskId) return false
        if (!activeTaskId && m.scope === 'task') return false
        return !query || `${m.subject ?? ''} ${m.content ?? ''} ${m.kind ?? ''}`.toLowerCase().includes(query)
      }),
    [memories, onlyAssociatedTaskSources, activeTaskId, query],
  )

  const saveLabel: Record<string, string> = {
    idle: '',
    dirty: '未保存',
    saving: '保存中…',
    saved: '已保存',
    error: '保存失败',
    conflict: '版本冲突',
  }

  return (
    <div className="canvas-studio">
      {editor && <dialog ref={editorRef} className="flow-editor" onCancel={() => setEditor(undefined)} onKeyDown={(e) => e.stopPropagation()}>
        <form onSubmit={(event) => {
          event.preventDefault()
          const data = new FormData(event.currentTarget)
          const text = String(data.get('text') || '').trim()
          if (!text) return
          editor.submit(text, String(data.get('objective') || ''), data.has('link'))
          setEditor(undefined)
        }}>
          <h2>{editor.title}</h2>
          {editor.long ? <textarea name="text" aria-label={editor.title} rows={6} defaultValue={editor.value} required placeholder="只用于本次交接，不自动写入记忆" /> :
            <input name="text" aria-label={editor.title} defaultValue={editor.value} required pattern=".*\S.*" />}
          {editor.sessions && <>
            <textarea name="objective" aria-label="任务目标" placeholder="任务目标（可选）" />
            {!!editor.sessions.length && <label><input type="checkbox" name="link" /> 同时关联画布引用的 {editor.sessions.length} 个会话</label>}
          </>}
          <div className="flow-actions"><button type="button" className="secondary" onClick={() => setEditor(undefined)}>取消</button><button>确定</button></div>
        </form>
      </dialog>}
      <header className="canvas-topbar">
        <div className="canvas-topbar-left">
          <select
            aria-label="切换画布" className="canvas-select-main"
            value={canvas?.id ?? ''}
            onChange={(e) => {
              const next = e.target.value
              if (next) void guardDirtySwitch(() => void openCanvas(next))
            }}
          >
            <option value="">选择画布（{canvases.length}）</option>
            {canvas && !canvases.some((c) => c.id === canvas.id) && <option value={canvas.id}>{canvas.title}</option>}
            {canvases.map((c) => (
              <option key={c.id} value={c.id}>
                {c.id === canvas?.id ? canvas.title : c.title} · r{c.id === canvas?.id ? canvas.current_revision : c.current_revision}{c.task_id ? '' : ' [独立]'}
              </option>
            ))}
          </select>
          <button className="secondary" aria-expanded={filters} onClick={() => setFilters(!filters)}>{filters ? '收起筛选' : '搜索画布'}</button>
          {filters && <><input
            className="canvas-search-input"
            placeholder="搜画布标题…"
            value={canvasQuery}
            onChange={(e) => setCanvasQuery(e.target.value)}
          />
          <select
            className="canvas-select-sm"
            value={projectFilter}
            onChange={(e) => setProjectFilter(e.target.value)}
          >
            <option value="">全部项目</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </select>
          <label className="canvas-check-inline">
            <input
              type="checkbox"
              checked={onlyUnassociated}
              onChange={(e) => setOnlyUnassociated(e.target.checked)}
            />
            <span>未关联任务</span>
          </label></>}
        </div>

        <div className="canvas-topbar-right">
          {canvas && (
            <span className={`canvas-status-pill is-${saveState}`}>
              {danglingIds.length > 0 ? `${danglingIds.length} 未连线` : (saveLabel[saveState] || `r${canvas.current_revision}`)}
            </span>
          )}
          {canvas && <button className="secondary" aria-expanded={sourcesOpen} onClick={() => setSourcesOpen(!sourcesOpen)}>{sourcesOpen ? '收起素材' : '显示素材'}</button>}
          <button className="secondary" disabled={!canvas} onClick={() => setEditor({ title: '重命名画布', value: canvas.title, submit: renameCanvasTitle })}>重命名</button>
          <button className="secondary" disabled={!canvas || saveState === 'saving'} onClick={() => void save().catch(() => {})}>保存</button>
          <button onClick={() => void guardDirtySwitch(() => void createCanvas())}>+ 新建画布</button>
        </div>
      </header>

      {/* Main 3-Zone Workspace */}
      {!canvas ? (
        <div className="canvas-empty-wrap">
          <div className="flow-start">
            <h2>从一段会话开始</h2>
            <p>{notice || '在历史里选取片段，或直接新建画布添加记忆和备注。'}</p>
            <div className="flow-actions"><button onClick={() => navigateTo('History')}>去选会话</button>
            <button className="secondary" onClick={() => void createCanvas()}>新建空白画布</button></div>
          </div>
        </div>
      ) : (
        <div className="canvas-workspace" data-sources={sourcesOpen}>
          {/* Left Panel: Sources Drawer */}
          <aside className="canvas-pane canvas-pane-left">
            <div className="canvas-tabs">
              <button className={leftTab === 'sessions' ? 'is-active' : ''} onClick={() => setLeftTab('sessions')}>
                会话 ({sourceSessions.length})
              </button>
              <button className={leftTab === 'memories' ? 'is-active' : ''} onClick={() => setLeftTab('memories')}>
                记忆 ({sourceMemories.length})
              </button>
              <button className={leftTab === 'tools' ? 'is-active' : ''} onClick={() => setLeftTab('tools')}>
                节点
              </button>
            </div>

            {leftTab !== 'tools' && (
              <div className="canvas-pane-controls">
                <input
                  placeholder={leftTab === 'sessions' ? '过滤会话标题或来源…' : '过滤记忆主题或内容…'}
                  value={sourceQuery}
                  onChange={(e) => setSourceQuery(e.target.value)}
                />
                <div className="canvas-pane-toggles">
                  {activeProjectId && leftTab === 'sessions' && (
                    <label className="canvas-check-inline">
                      <input type="checkbox" checked={showAllSessions} onChange={(e) => setShowAllSessions(e.target.checked)} />
                      <span>显示全部项目</span>
                    </label>
                  )}
                  {activeTaskId && (
                    <label className="canvas-check-inline">
                      <input
                        type="checkbox"
                        checked={onlyAssociatedTaskSources}
                        onChange={(e) => setOnlyAssociatedTaskSources(e.target.checked)}
                      />
                      <span>只看当前任务</span>
                    </label>
                  )}
                </div>
              </div>
            )}

            <div className="canvas-pane-scroll">
              {leftTab === 'sessions' && (
                <div className="canvas-source-list">
                  {sourceSessions.map((s: any) => (
                    <div
                      key={s.id}
                      className="canvas-source-card"
                      draggable
                      onDragStart={(e) => {
                        e.dataTransfer.setData('application/amh-source', 'session')
                        e.dataTransfer.setData('text/plain', s.id)
                        e.dataTransfer.effectAllowed = 'copy'
                      }}
                    >
                      <div className="canvas-source-card-top">
                        <ProviderBadge value={s.provider || 'agent'} />
                        {s.project_id && (
                          <span className="canvas-mini-tag">{projectMap.get(s.project_id) ?? '项目'}</span>
                        )}
                        <button className="canvas-add-btn" title="加入画布并自动连线" onClick={() => addNode('session', s.id)}>
                          +
                        </button>
                      </div>
                      <div className="canvas-source-card-title" title={s.title || s.id}>
                        {s.title || s.source_session_id || s.id}
                      </div>
                      <div className="canvas-source-card-meta">
                        <span>{formatDateTime(s.updated_at || s.started_at)}</span>
                      </div>
                    </div>
                  ))}
                  {!sourceSessions.length && <p className="canvas-empty-hint">暂无匹配的会话记录。</p>}
                </div>
              )}

              {leftTab === 'memories' && (
                <div className="canvas-source-list">
                  {sourceMemories.map((m: any) => (
                    <div
                      key={m.id}
                      className="canvas-source-card"
                      draggable
                      onDragStart={(e) => {
                        e.dataTransfer.setData('application/amh-source', 'memory')
                        e.dataTransfer.setData('text/plain', m.id)
                        e.dataTransfer.effectAllowed = 'copy'
                      }}
                    >
                      <div className="canvas-source-card-top">
                        <span className="canvas-mini-tag">{m.kind}</span>
                        <span className="canvas-mini-tag">r{m.current_revision}</span>
                        <button className="canvas-add-btn" title="加入画布并自动连线" onClick={() => addNode('memory', m.id)}>
                          +
                        </button>
                      </div>
                      <div className="canvas-source-card-title" title={m.content}>{m.subject}</div>
                      <div className="canvas-source-card-meta">{m.content?.slice(0, 56)}</div>
                    </div>
                  ))}
                  {!sourceMemories.length && <p className="canvas-empty-hint">暂无可用已确认记忆。</p>}
                </div>
              )}

              {leftTab === 'tools' && (
                <div className="canvas-tool-grid">
                  <button className="canvas-tool-btn" onClick={() => addNode('note')}>
                    <strong>📝 添加备注节点</strong>
                    <span>补充本次交接说明，不写入长期记忆</span>
                  </button>
                  <button className="canvas-tool-btn" onClick={() => addNode('excerpt')}>
                    <strong>✂️ 添加事件选段</strong>
                    <span>去会话历史选择文字或事件</span>
                  </button>
                  <button className="canvas-tool-btn" onClick={() => addNode('context')}>
                    <strong>📤 添加输出节点</strong>
                    <span>同一画布可并行多个不同用途的输出</span>
                  </button>
                </div>
              )}
            </div>
          </aside>

          {/* Center Stage: Mature ReactFlow Graph */}
          <main
            ref={stage} className="canvas-stage"
            onDrop={onDrop}
            onDragOver={(e) => {
              e.preventDefault()
              e.dataTransfer.dropEffect = 'copy'
            }}
          >
            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={CANVAS_NODE_TYPES}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onEdgeClick={(_e, edge) => {
                setSelectedEdgeId(edge.id)
                setInspectedId(null)
                setRightTab('properties')
              }}
              onNodeClick={(_e, node) => {
                setInspectedId(node.id)
                setSelectedEdgeId(null)
                if (node.data.nodeType === 'context') {
                  setOutputNodeId(node.id)
                  setRightTab('preview')
                } else setRightTab('properties')
              }}
              onPaneClick={() => {
                setRightTab('preview')
                setInspectedId(null)
                setSelectedEdgeId(null)
              }}
              onSelectionChange={({ nodes: sel }) => setSelectedNodeIds((sel ?? []).map((n) => n.id))}
              onNodeDragStart={() => {
                isDraggingRef.current = true
                recordHistory()
              }}
              onNodeDragStop={() => {
                isDraggingRef.current = false
                markDirty()
              }}
              onNodesDelete={() => {
                recordHistory()
                markDirty()
              }}
              onEdgesDelete={() => {
                recordHistory()
                markDirty()
              }}
              onNodeDoubleClick={(_e, node) => renameNode(node)}
              deleteKeyCode={['Backspace', 'Delete']}
              panOnScroll
              zoomOnScroll={false}
              zoomOnPinch
              zoomOnDoubleClick={false}
              multiSelectionKeyCode={['Meta', 'Control']}
              snapToGrid
              snapGrid={[16, 16]}
              minZoom={0.25}
              maxZoom={1.8}
              proOptions={{ hideAttribution: true }}
            >
              <FitCanvas version={fitVersion} />
              <Background variant={BackgroundVariant.Dots} gap={20} size={1.2} />
              <Controls showInteractive={false} />
              {nodes.length > 5 && <MiniMap
                pannable
                zoomable
                nodeStrokeWidth={2}
                style={{ width: 120, height: 76 }}
              />}

              <Panel position="top-left" className="canvas-floating-toolbar">
                <button className="secondary" onClick={() => addNode('note')}>+ 备注</button>
                <button className="secondary" onClick={() => addNode('context')}>+ 输出</button>
                <button className="secondary" onClick={autoLayout}>整理布局</button>
                <button className="secondary" title="按住 ⌘ 或 Ctrl 多选素材，组合为新输出" disabled={!selectedNodeIds.length} onClick={mergeSelection}>合并选中</button>
                <button className="secondary" title="⌘Z" disabled={!historyRef.current.past.length} onClick={undo}>撤销</button>
                <button className="secondary" title="⇧⌘Z" disabled={!historyRef.current.future.length} onClick={redo}>重做</button>
              </Panel>

              {(notice || saveState === 'conflict' || saveState === 'error') && (
                <Panel position="top-center" className={`canvas-floating-toast is-${saveState}`}>
                  <span>{notice || (saveState === 'conflict' ? '画布版本冲突' : '保存失败')}</span>
                  {saveState === 'conflict' && (
                    <>
                      <button className="secondary" onClick={() => void saveAsCopy()}>另存副本</button>
                      <button className="secondary" onClick={() => void openCanvas(canvas.id)}>重新加载</button>
                    </>
                  )}
                  {saveState === 'error' && (
                    <button className="secondary" onClick={() => void save().catch(() => {})}>重试</button>
                  )}
                  <button className="canvas-toast-close" onClick={() => setNotice('')}>×</button>
                </Panel>
              )}
            </ReactFlow>
          </main>

          {/* Right Panel: Output Preview & Properties */}
          <aside className="canvas-pane canvas-pane-right">
            <div className="canvas-tabs">
              <button className={rightTab === 'preview' ? 'is-active' : ''} onClick={() => setRightTab('preview')}>
                生成与对话
              </button>
              <button className={rightTab === 'properties' ? 'is-active' : ''} onClick={() => setRightTab('properties')}>
                编辑与关联
              </button>
            </div>

            <div className="canvas-pane-scroll">
              {rightTab === 'preview' ? (
                <div className="canvas-panel-stack">
                  <div className="canvas-field-grid">
                    <label className="canvas-field">
                      <span>输出节点</span>
                      <select value={outputNodeId} onChange={(e) => setOutputNodeId(e.target.value)}>
                        <option value="">选择输出…</option>
                        {outputs.map((n) => (
                          <option key={n.id} value={n.id}>{n.data.label}</option>
                        ))}
                      </select>
                    </label>
                    <label className="canvas-field">
                      <span>输出目的</span>
                      <select value={purpose} onChange={(e) => setPurpose(e.target.value)}>
                        {PURPOSES.map((p) => (
                          <option key={p.value} value={p.value}>{p.label}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <details className="flow-options">
                    <summary>生成设置 · {budget} tokens · {useLlm ? '远程' : '本地'}</summary>
                    <div className="canvas-field-grid">
                    <label className="canvas-field">
                      <span>预算 Tokens</span>
                      <input type="number" min={100} step={500} value={budget} onChange={(e) => setBudget(Number(e.target.value))} />
                    </label>
                    <label className="canvas-field">
                      <span>目标模型</span>
                      <input placeholder="可选，如 gpt-4o" value={model} onChange={(e) => setModel(e.target.value)} />
                    </label>
                  </div>

                  <label className="canvas-field">
                    <span>目标 Agent（可选）</span>
                    <input placeholder="例如 Codex / Claude Code" value={targetAgent} onChange={(e) => setTargetAgent(e.target.value)} />
                  </label>

                  <div className="canvas-check-stack">
                    <label className="canvas-check-inline">
                      <input type="checkbox" checked={strict} onChange={(e) => setStrict(e.target.checked)} />
                      <span>严格预算模式</span>
                    </label>
                    <label className="canvas-check-inline">
                      <input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} />
                      <span>交接预览超出预算时尝试远程压缩（需授权）</span>
                    </label>
                  </div>

                  </details>
                  <div className="canvas-btn-row">
                    <button onClick={previewOutput} disabled={!outputNodeId || !!working}>{working === 'preview' ? '正在生成…' : '生成交接预览'}</button>
                    <button className="secondary" onClick={() => void extractMemoriesFromOutput()} disabled={!outputNodeId || !!working}>{working === 'memory' ? '正在提取…' : '本地规则提取'}</button>
                  </div>

                  {runId && <button className="secondary" onClick={() => {
                    localStorage.setItem(MEMORY_RUN, JSON.stringify({ run_id: runId, task_id: activeTaskId }))
                    navigateTo('Memories')
                  }}>查看提取进度与结果 →</button>}
                  {!preview && !memoryPreview && <small className="muted">规则提取按关键词生成候选记忆。要用模型完整归纳，请从侧栏打开「手动压缩」。</small>}
                  {previewError && <div className="canvas-alert is-error">{previewError}</div>}
                  {previewStale && <div className="canvas-alert is-warn">画布或参数已变更，请重新生成预览。</div>}

                  {memoryPreview && (
                    <div className="canvas-subcard">
                      <strong>本地记忆候选预览（{memoryPreview.length} 条，未入库）</strong>
                      <HarnessButton title="本地候选记忆 · 未复核" text={memoryMessage(memoryPreview)} target={targetAgent} projectId={activeProjectId} />
                      {memoryPreview.map((c, idx) => (
                        <div key={idx} className="canvas-mem-item">
                          <span className="canvas-mini-tag">{c.kind}</span> {c.content}
                        </div>
                      ))}
                    </div>
                  )}

                  {preview && (
                    <div className="canvas-preview-box">
                      <div className="canvas-preview-meta">
                        <span>{preview.budget?.actual_tokens} / {preview.budget?.effective_tokens} tok</span>
                        <span>证据 {preview.evidence?.length ?? 0}</span>
                        <span>省略 {preview.omitted?.length ?? 0}</span>
                      </div>
                      <HarnessButton primary title={canvas?.title || '画布预览'} text={preview.text} disabled={previewStale || !!working}
                        target={targetAgent} projectId={activeProjectId} />
                      <pre className="markdown canvas-preview-text">{preview.text}</pre>
                      <div className="canvas-btn-row">
                        <button disabled={previewStale}
                          className="secondary"
                          onClick={() => {
                            void navigator.clipboard.writeText(preview.text).then(() => setNotice('已复制预览正文'), () => setNotice('复制失败，请手动选择正文'))
                          }}
                        >
                          复制正文
                        </button>
                        <button onClick={commitPreview} disabled={previewStale}>保存快照</button>
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <div className="canvas-panel-stack">
                  <div className="canvas-subcard">
                    <strong>画布归属与任务关联</strong>
                    <div className="canvas-kv">
                      <span>所属项目</span>
                      <strong>{activeProjectId ? (projectMap.get(activeProjectId) ?? activeProjectId) : '未归属草稿（仅本地可见）'}</strong>
                    </div>
                    <label className="canvas-field">
                      <span>关联任务</span>
                      <select value={activeTaskId} onChange={(e) => void associateWithTask(e.target.value)}>
                        <option value="">未关联（独立画布）</option>
                        {tasks
                          .filter((t) => !activeProjectId || !t.project_id || t.project_id === activeProjectId)
                          .map((t) => (
                            <option key={t.id} value={t.id}>{t.title}</option>
                          ))}
                      </select>
                    </label>
                    <div className="canvas-btn-row">
                      <button className="secondary" onClick={() => void createAndAssociateTask()}>新建并关联任务</button>
                      {activeTaskId && (
                        <button className="secondary" onClick={() => void associateWithTask('')}>解除关联</button>
                      )}
                    </div>
                  </div>

                  {selectedEdge && (
                    <div className="canvas-subcard">
                      <strong>连线规则</strong>
                      <div className="canvas-edge-pills">
                        {(['include', 'reference', 'exclude'] as EdgeKind[]).map((kind) => (
                          <button
                            key={kind}
                            className={selectedEdge.data?.edgeType === kind ? '' : 'secondary'}
                            onClick={() => updateSelectedEdge({ edgeType: kind })}
                          >
                            {EDGE_LABELS[kind]}
                          </button>
                        ))}
                      </div>
                      <div className="canvas-btn-row">
                        <button
                          className="secondary"
                          onClick={() => updateSelectedEdge({ pinned: !selectedEdge.data?.pinned })}
                        >
                          {selectedEdge.data?.pinned ? '取消固定' : '固定优先保留'}
                        </button>
                        <button className="secondary" onClick={deleteSelectedEdge}>删除连线</button>
                      </div>
                    </div>
                  )}

                  {selectedNode && (
                    <div className="canvas-subcard">
                      <strong>节点：{selectedNode.data.label}</strong>
                      <span className="muted">{selectedNode.data.nodeType} · {selectedNode.id}</span>
                      {selectedNode.data.nodeType === 'session' && (
                        <label className="canvas-field">
                          <span>会话范围</span>
                          <select
                            value={selectedNode.data.payload?.mode ?? 'snapshot'}
                            onChange={(e) => {
                              const mode = e.target.value
                              recordHistory()
                              setNodes((cur) =>
                                cur.map((n) => {
                                  if (n.id !== selectedNode.id) return n
                                  const payload: Record<string, any> = { ...(n.data.payload ?? {}), mode }
                                  delete payload.event_ids
                                  return { ...n, data: { ...n.data, payload } }
                                }),
                              )
                              markDirty()
                            }}
                          >
                            <option value="snapshot">快照 · 保存时固定范围</option>
                            <option value="live">实时 · 包含后续消息</option>
                          </select>
                        </label>
                      )}
                      <div className="canvas-btn-row">
                        <button className="secondary" onClick={() => renameNode(selectedNode)}>{selectedNode.data.nodeType === 'note' ? '编辑备注' : '重命名'}</button>
                        <button className="secondary" onClick={() => removeNode(selectedNode)}>删除节点</button>
                      </div>
                      {selectedNode.data.payload?.session_id && (
                        <button className="secondary" onClick={() => locateSource(selectedNode)}>在历史中定位</button>
                      )}
                    </div>
                  )}

                  {!selectedNode && !selectedEdge && (
                    <p className="canvas-empty-hint">点击画布中的任意节点或连线，可在此调整详细属性。</p>
                  )}
                </div>
              )}
            </div>
          </aside>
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
