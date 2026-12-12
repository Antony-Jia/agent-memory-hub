import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactFlow, {
  Background,
  Controls,
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
} from 'reactflow'
import 'reactflow/dist/style.css'
import { api } from '../api/client'
import { EmptyState, PageHeader } from '../components/Layout'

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

export function Canvas() {
  const [tasks, setTasks] = useState<any[]>([])
  const [taskId, setTaskId] = useState('')
  const [canvases, setCanvases] = useState<any[]>([])
  const [canvas, setCanvas] = useState<any>()
  const [nodes, setNodes] = useState<Node[]>([])
  const [edges, setEdges] = useState<Edge[]>([])
  const [selectedEdge, setSelectedEdge] = useState<Edge | null>(null)
  const [outputNodeId, setOutputNodeId] = useState('')
  const [budget, setBudget] = useState(8000)
  const [useLlm, setUseLlm] = useState(false)
  const [preview, setPreview] = useState<any>()
  const [memories, setMemories] = useState<any[]>([])
  const [notice, setNotice] = useState('')
  const [selectedNodeIds, setSelectedNodeIds] = useState<string[]>([])
  const historyRef = useRef<{ past: string[]; future: string[] }>({ past: [], future: [] })

  useEffect(() => { api.tasks().then(setTasks).catch(console.error) }, [])
  const task = useMemo(() => tasks.find((item) => item.id === taskId), [tasks, taskId])

  async function loadCanvases(nextTaskId = taskId) {
    if (!nextTaskId) return
    const rows = await api.canvases(nextTaskId)
    setCanvases(rows)
    if (!canvas && rows[0]) await openCanvas(rows[0].id)
  }

  useEffect(() => {
    setCanvas(undefined)
    setPreview(undefined)
    if (!taskId) return
    loadCanvases(taskId).catch(console.error)
    api.memories({ task_id: taskId, state: 'confirmed' }).then((result) => setMemories(result.items ?? [])).catch(console.error)
  }, [taskId])

  async function openCanvas(id: string) {
    const row = await api.canvas(id)
    setCanvas(row)
    const flow = toFlow(row.graph)
    setNodes(flow.nodes)
    setEdges(flow.edges)
    const output = flow.nodes.find((node) => node.data.nodeType === 'context')
    setOutputNodeId(output?.id ?? '')
    setPreview(undefined)
    historyRef.current = { past: [], future: [] }
  }

  async function createCanvas() {
    if (!taskId) return
    const title = prompt('画布标题', '交接画布') || '交接画布'
    const outputId = `out-${Date.now()}`
    const graph = {
      nodes: [{ id: outputId, type: 'context', label: '开发续接', data: {}, position: { x: 420, y: 80 } }],
      edges: [],
      viewport: {},
    }
    const created = await api.createCanvas({ task_id: taskId, title, graph })
    await loadCanvases(taskId)
    await openCanvas(created.id)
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
  }, [])

  function addNode(type: string, refId?: string) {
    recordHistory()
    const id = `${type}-${Date.now()}-${Math.floor(Math.random() * 1000)}`
    let payload: Record<string, unknown> = {}
    let label = type
    if (type === 'session') {
      payload = { session_id: refId }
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
      position: { x: 80 + nodes.length * 24, y: 80 + nodes.length * 28 },
      data: { label, nodeType: type, payload },
      type: type === 'context' ? 'output' : 'default',
    }
    setNodes((current) => [...current, node])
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

  async function save() {
    if (!canvas) return
    const saved = await api.saveCanvas(canvas.id, {
      base_revision: canvas.current_revision,
      title: canvas.title,
      nodes: businessNodes(nodes),
      edges: businessEdges(edges),
      viewport: {},
    })
    setCanvas(saved)
    setNotice(`已保存 revision ${saved.current_revision}`)
    return saved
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
    if (!canvas || !outputNodeId) return
    const saved = await save()
    const revision = saved?.current_revision ?? canvas.current_revision
    const result = await api.previewContext({
      task_id: taskId,
      canvas_id: canvas.id,
      canvas_revision: revision,
      output_node_id: outputNodeId,
      purpose: 'continue',
      budget_tokens: budget,
      strict: false,
      use_llm: useLlm,
    })
    setPreview(result)
  }

  async function commitPreview() {
    if (!preview) return
    await api.commitContext({
      preview_id: preview.preview_id,
      input_hash: preview.input_hash,
      content_hash: preview.content_hash,
      request_id: `desktop-${preview.preview_id}`,
    })
    alert('上下文快照已保存，可在 Handoffs 或 MCP 中读取。')
  }

  const outputs = nodes.filter((node) => node.data.nodeType === 'context')

  return (
    <div>
      <PageHeader
        eyebrow="Canvas Merge"
        title="交接画布"
        subtitle="以非破坏性方式选择会话、原文、记忆和备注，合并成可撤销、可追踪的上下文输出。"
        actions={<button onClick={createCanvas} disabled={!taskId}>新建画布</button>}
      />
      <div className="card filter-panel">
        <select value={taskId} onChange={(event) => setTaskId(event.target.value)}>
          <option value="">选择任务</option>
          {tasks.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select>
        <select value={canvas?.id ?? ''} onChange={(event) => event.target.value && openCanvas(event.target.value)}>
          <option value="">选择画布</option>
          {canvases.map((item) => <option key={item.id} value={item.id}>{item.title} · r{item.current_revision}</option>)}
        </select>
        <button className="secondary" disabled={!taskId} onClick={() => addNode('context')}>添加输出</button>
        <button className="secondary" disabled={!taskId} onClick={() => addNode('note')}>添加备注</button>
        <button className="secondary" disabled={!taskId} onClick={() => addNode('excerpt')}>添加事件选段</button>
        <select value="" onChange={(event) => { if (event.target.value) addNode('session', event.target.value) }}>
          <option value="">添加关联会话</option>
          {(task?.sessions ?? []).map((session: any) => <option key={session.id} value={session.id}>{session.provider} / {session.title || session.id}</option>)}
        </select>
        <select value="" onChange={(event) => { if (event.target.value) addNode('memory', event.target.value) }}>
          <option value="">添加已确认记忆</option>
          {memories.map((memory) => <option key={memory.id} value={memory.id}>{memory.subject} r{memory.current_revision}</option>)}
        </select>
        <button className="secondary" disabled={!canvas || !selectedNodeIds.length} onClick={mergeSelection}>合并为上下文</button>
        <button className="secondary" disabled={!canvas} onClick={undo}>撤销</button>
        <button className="secondary" disabled={!canvas} onClick={redo}>重做</button>
        <button onClick={save} disabled={!canvas}>保存画布</button>
      </div>
      {notice && <div className="card muted">{notice}</div>}
      {!canvas && <EmptyState text="选择任务并创建或打开画布。" />}
      {canvas && (
        <div className="canvas-layout">
          <div className="card canvas-card">
            <ReactFlow
              nodes={nodes}
              edges={edges}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onEdgeClick={(_event, edge) => setSelectedEdge(edge)}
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
            <input type="number" value={budget} onChange={(event) => setBudget(Number(event.target.value))} />
            <label className="check-row"><input type="checkbox" checked={useLlm} onChange={(event) => setUseLlm(event.target.checked)} /> 允许本次远程压缩</label>
            <button onClick={previewOutput} disabled={!outputNodeId}>生成预算预览</button>
            {preview && (
              <>
                <div className="muted">
                  Token：{preview.budget?.actual_tokens}/{preview.budget?.effective_tokens} · evidence {preview.evidence?.length ?? 0} · omitted {preview.omitted?.length ?? 0}
                </div>
                <pre className="markdown canvas-preview">{preview.text}</pre>
                <button onClick={commitPreview}>按预览原文保存快照</button>
              </>
            )}
            {!preview && <p className="muted">默认使用本地确定性合并；勾选远程压缩时也必须有项目授权，失败会回退本地。保存时复查来源和正文哈希，不会再次改写。</p>}
          </div>
        </div>
      )}
    </div>
  )
}
