import { memo } from 'react'
import { Handle, Position, type NodeProps } from 'reactflow'

export interface CanvasNodeData {
  label: string
  nodeType: 'session' | 'excerpt' | 'memory' | 'artifact' | 'note' | 'context'
  payload?: Record<string, any>
  subtitle?: string
  badge?: string
  onDelete?: (id: string) => void
  onRename?: (id: string) => void
}

const NODE_META: Record<
  CanvasNodeData['nodeType'],
  { tag: string; accent: string; icon: string }
> = {
  session: { tag: '会话', accent: 'node-session', icon: '💬' },
  excerpt: { tag: '选段', accent: 'node-excerpt', icon: '✂️' },
  memory: { tag: '记忆', accent: 'node-memory', icon: '🧠' },
  note: { tag: '备注', accent: 'node-note', icon: '📝' },
  artifact: { tag: '产物', accent: 'node-artifact', icon: '📎' },
  context: { tag: '输出', accent: 'node-context', icon: '📤' },
}

function summarizePayload(type: CanvasNodeData['nodeType'], payload: Record<string, any> = {}): string {
  if (type === 'session') {
    const mode = payload.mode === 'live' ? '实时' : '快照'
    const count = Array.isArray(payload.event_ids) ? ` · ${payload.event_ids.length} 条事件` : ''
    return `${mode}模式${count}`
  }
  if (type === 'excerpt') {
    const count = Array.isArray(payload.event_ids) ? payload.event_ids.length : 0
    return `${count} 条事件选段`
  }
  if (type === 'memory') {
    return `r${payload.revision ?? 1}`
  }
  if (type === 'note') {
    const text = String(payload.text ?? '').trim()
    return text.length > 48 ? `${text.slice(0, 48)}…` : text || '空白备注'
  }
  if (type === 'artifact') {
    return String(payload.display_path ?? payload.path ?? payload.artifact_id ?? '产物引用')
  }
  if (type === 'context') {
    return String(payload.purpose ?? '上下文交接输出')
  }
  return ''
}

export const CanvasCardNode = memo(function CanvasCardNode({ id, data, selected }: NodeProps<CanvasNodeData>) {
  const meta = NODE_META[data.nodeType] ?? NODE_META.note
  const isOutput = data.nodeType === 'context'
  const subtitle = data.subtitle || summarizePayload(data.nodeType, data.payload)

  return (
    <div className={`amh-node ${meta.accent} ${selected ? 'is-selected' : ''}`}>
      {isOutput && (
        <Handle
          type="target"
          position={Position.Left}
          className="amh-handle amh-handle-target"
          title="拖入来源连接"
        />
      )}
      {!isOutput && (
        <Handle
          type="target"
          position={Position.Left}
          className="amh-handle amh-handle-target"
          title="上游输入"
        />
      )}
      <div className="amh-node-header">
        <span className="amh-node-icon" aria-hidden="true">{meta.icon}</span>
        <span className="amh-node-type">{meta.tag}</span>
        {data.badge && <span className="amh-node-badge">{data.badge}</span>}
      </div>
      <div className="amh-node-body">
        <div className="amh-node-title" title={data.label}>{data.label || id}</div>
        {subtitle && <div className="amh-node-sub" title={subtitle}>{subtitle}</div>}
      </div>
      {!isOutput && (
        <Handle
          type="source"
          position={Position.Right}
          className="amh-handle amh-handle-source"
          title="拖拽连接到输出节点"
        />
      )}
    </div>
  )
})

export const CANVAS_NODE_TYPES = {
  amhNode: CanvasCardNode,
}
