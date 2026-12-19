export interface CanvasHandoffItem {
  kind: 'session' | 'excerpt' | 'memory' | 'artifact'
  task_id?: string
  project_id?: string
  session_id?: string
  event_ids?: string[]
  ranges?: Record<string, { start: number; end: number; hash?: string }>
  memory_id?: string
  revision?: number
  artifact_id?: string
  label?: string
  target_mode?: 'current' | 'new' | 'existing'
  target_canvas_id?: string
}

export const LAST_CANVAS = 'amh:last-canvas'
export const MEMORY_RUN = 'amh:memory-run'

const KEY = 'amh:canvas-pending'
const MAX_ITEMS = 50

export function queueCanvasItems(items: CanvasHandoffItem[]) {
  if (!items.length) return
  let pending: CanvasHandoffItem[] = []
  try {
    pending = JSON.parse(localStorage.getItem(KEY) ?? '[]')
  } catch {
    pending = []
  }
  if (!Array.isArray(pending)) pending = []
  pending.push(...items)
  localStorage.setItem(KEY, JSON.stringify(pending.slice(-MAX_ITEMS)))
  window.dispatchEvent(new Event('amh:canvas-items'))
}

export function peekCanvasItems(): CanvasHandoffItem[] {
  let pending: CanvasHandoffItem[] = []
  try {
    pending = JSON.parse(localStorage.getItem(KEY) ?? '[]')
  } catch {
    pending = []
  }
  return Array.isArray(pending) ? pending : []
}

export function clearCanvasItems() {
  localStorage.removeItem(KEY)
}

export function consumeCanvasItems(): CanvasHandoffItem[] {
  let pending: CanvasHandoffItem[] = []
  try {
    pending = JSON.parse(localStorage.getItem(KEY) ?? '[]')
  } catch {
    pending = []
  }
  if (pending.length) localStorage.removeItem(KEY)
  return Array.isArray(pending) ? pending : []
}

export function utf16RangeToCodePointRange(text: string, utf16Start: number, utf16End: number): { start: number; end: number; slice: string } {
  const safeStart = Math.max(0, Math.min(utf16Start, text.length))
  const safeEnd = Math.max(safeStart, Math.min(utf16End, text.length))
  const slice = text.slice(safeStart, safeEnd)
  const start = Array.from(text.slice(0, safeStart)).length
  const end = start + Array.from(slice).length
  return { start, end, slice }
}

export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
}
