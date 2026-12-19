import { invoke } from '@tauri-apps/api/core'

let apiBase = import.meta.env.VITE_AMH_API ?? 'http://127.0.0.1:8765'
let runtimeToken = ''

export const API_BASE = apiBase

export function getToken(): string {
  if (runtimeToken) return runtimeToken
  const stored = localStorage.getItem('amh-token')
  if (stored) return stored
  return import.meta.env.DEV ? (import.meta.env.VITE_AMH_TOKEN ?? '') : ''
}

export function setToken(token: string) {
  localStorage.setItem('amh-token', token)
}

export function configureApi(base: string, token?: string) {
  apiBase = base
  if (token) setToken(token)
}

export async function initDesktopApi(): Promise<boolean> {
  if (!('__TAURI_INTERNALS__' in window)) return false
  const deadline = Date.now() + 240_000
  while (Date.now() < deadline) {
    try {
      const config = await invoke<{ api_base?: string; token?: string } | null>('local_api_config')
      if (config?.api_base) {
        apiBase = config.api_base
        if (config.token) runtimeToken = config.token
        return true
      }
    } catch (error) {
      console.warn('desktop api bootstrap failed', error)
    }
    await new Promise((resolve) => setTimeout(resolve, 500))
  }
  return false
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  headers.set('content-type', 'application/json')
  const token = getToken()
  if (token) headers.set('x-amh-token', token)
  const response = await fetch(`${apiBase}${path}`, { ...init, headers })
  if (!response.ok) throw new Error(await response.text())
  const type = response.headers.get('content-type') ?? ''
  return (type.includes('text/plain') ? await response.text() : await response.json()) as T
}

function qs(params: Record<string, string | number | boolean | undefined | null>) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  compressionPreview: (body: object) => request<any>('/api/v1/compression/preview', { method: 'POST', body: JSON.stringify(body) }),
  compress: (body: object) => request<{content: string; model: string}>('/api/v1/compression/run', { method: 'POST', body: JSON.stringify(body) }),
  compressionCopies: () => request<any[]>('/api/v1/compression/copies'),
  compressionCopy: (id: string) => request<any>('/api/v1/compression/copies/' + id),
  saveCompression: (body: object) => request<{id: string}>('/api/v1/compression/copies', { method: 'POST', body: JSON.stringify(body) }),
  dashboard: () => request<any>('/api/v1/dashboard'),
  sources: () => request<any[]>('/api/v1/sources'),
  sourceStatus: () => request<any[]>('/api/v1/sources/status'),
  discoverSources: () => request<any[]>('/api/v1/sources/discover', { method: 'POST' }),
  syncAll: () => request<any>('/api/v1/sync', { method: 'POST' }),
  syncSource: (id: string) => request<any>(`/api/v1/sources/${id}/sync`, { method: 'POST' }),
  setSourceEnabled: (id: string, enabled: boolean) =>
    request<any>(`/api/v1/sources/${id}`, { method: 'PATCH', body: JSON.stringify({ enabled }) }),
  sessions: (filters: Record<string, string> = {}) => {
    const params = new URLSearchParams(Object.entries(filters).filter(([, value]) => value))
    const suffix = params.size ? `?${params}` : ''
    return request<any[]>(`/api/v1/sessions${suffix}`)
  },
  projects: () => request<any[]>('/api/v1/projects'),
  session: (id: string) => request<any>(`/api/v1/sessions/${id}`),
  sessionEvents: (id: string, params: Record<string, string | number | undefined> = {}) => request<any>(`/api/v1/sessions/${id}/events${qs(params)}`),
  branches: (id: string) => request<any>(`/api/v1/sessions/${id}/branches`),
  syncTranscript: (id: string) => request<any>(`/api/v1/sessions/${id}/sync-transcript`, { method: 'POST', body: JSON.stringify({}) }),
  events: (params = '') => request<any[]>(`/api/v1/events${params}`),
  tasks: () => request<any[]>('/api/v1/tasks'),
  tasksWithTags: () => request<any[]>('/api/v1/tasks?include_tags=true'),
  createTask: (title: string, objective?: string, projectId?: string) =>
    request<any>('/api/v1/tasks', { method: 'POST', body: JSON.stringify({ title, objective, project_id: projectId || null }) }),
  updateTaskStatus: (taskId: string, status: string) =>
    request<any>(`/api/v1/tasks/${taskId}`, { method: 'PATCH', body: JSON.stringify({ status }) }),
  updateTask: (taskId: string, patch: Record<string, unknown>) =>
    request<any>(`/api/v1/tasks/${taskId}`, { method: 'PATCH', body: JSON.stringify(patch) }),
  taskCandidates: (taskId: string) => request<any>(`/api/v1/tasks/${taskId}/candidates`),
  reviewCandidate: (taskId: string, sessionId: string, action: 'link' | 'ignore' | 'reset') =>
    request<any>(`/api/v1/tasks/${taskId}/candidates/${sessionId}`, { method: 'PUT', body: JSON.stringify({ action }) }),
  linkSession: (taskId: string, sessionId: string) =>
    request<any>(`/api/v1/tasks/${taskId}/sessions`, { method: 'POST', body: JSON.stringify({ session_id: sessionId }) }),
  mergeTasks: (taskId: string, sourceTaskIds: string[]) =>
    request<any>(`/api/v1/tasks/${taskId}/merge`, { method: 'POST', body: JSON.stringify({ source_task_ids: sourceTaskIds }) }),
  splitTask: (taskId: string, sessionIds: string[], newTitle: string) =>
    request<any>(`/api/v1/tasks/${taskId}/split`, { method: 'POST', body: JSON.stringify({ session_ids: sessionIds, new_title: newTitle }) }),
  createHandoff: (taskId: string, targetAgent?: string) =>
    request<any>(`/api/v1/tasks/${taskId}/handoff`, { method: 'POST', body: JSON.stringify({ export: false, target_agent: targetAgent || null, use_llm: false }) }),
  handoffs: (params: Record<string, string | number | undefined> = {}) => request<any[]>(`/api/v1/handoffs${qs(params)}`),
  handoff: (id: string, format: 'json' | 'markdown' = 'json') => request<any>(`/api/v1/handoffs/${id}?format=${format}`),
  shutdownCheckpoint: () => request<any>('/api/v1/handoffs/shutdown-checkpoint', { method: 'POST', body: JSON.stringify({}) }),
  handoffPrompt: (id: string) => request<string>(`/api/v1/handoffs/${id}/prompt`),
  exportHandoff: (id: string) => request<any>(`/api/v1/handoffs/${id}/export`, { method: 'POST', body: JSON.stringify({}) }),
  compareHandoffs: (a: string, b: string) => request<any>(`/api/v1/handoffs/compare?a=${a}&b=${b}`),
  memories: (params: Record<string, string | number | undefined> = {}) => request<any>(`/api/v1/memories${qs(params)}`),
  memory: (id: string) => request<any>(`/api/v1/memories/${id}`),
  createMemory: (body: Record<string, unknown>) => request<any>('/api/v1/memories', { method: 'POST', body: JSON.stringify(body) }),
  patchMemory: (id: string, body: Record<string, unknown>) => request<any>(`/api/v1/memories/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  reviewMemory: (id: string, body: Record<string, unknown>) => request<any>(`/api/v1/memories/${id}/review`, { method: 'POST', body: JSON.stringify(body) }),
  createMemoryRun: (body: Record<string, unknown>) => request<any>('/api/v1/memory-runs', { method: 'POST', body: JSON.stringify(body) }),
  estimateMemoryRun: (body: Record<string, unknown>) => request<any>('/api/v1/memory-runs/estimate', { method: 'POST', body: JSON.stringify(body) }),
  memoryRun: (id: string) => request<any>(`/api/v1/memory-runs/${id}`),
  cancelMemoryRun: (id: string) => request<any>(`/api/v1/memory-runs/${id}/cancel`, { method: 'POST' }),
  retryMemoryRun: (id: string) => request<any>(`/api/v1/memory-runs/${id}/retry`, { method: 'POST' }),
  canvases: (taskId?: string, params: Record<string, string | number | boolean | undefined> = {}) =>
    request<any[]>(`/api/v1/canvases${qs({ task_id: taskId, ...params })}`),
  canvasesPage: (params: Record<string, string | number | boolean | undefined> = {}) =>
    request<any>(`/api/v1/canvases/page${qs(params)}`),
  createCanvas: (body: Record<string, unknown>) => request<any>('/api/v1/canvases', { method: 'POST', body: JSON.stringify(body) }),
  canvas: (id: string, revision?: number) => request<any>(`/api/v1/canvases/${id}${qs({ revision })}`),
  saveCanvas: (id: string, body: Record<string, unknown>) => request<any>(`/api/v1/canvases/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  associateCanvas: (id: string, body: Record<string, unknown>) =>
    request<any>(`/api/v1/canvases/${id}/association`, { method: 'PATCH', body: JSON.stringify(body) }),
  previewCanvas: (id: string, revision: number, outputNodeId: string) =>
    request<any>(`/api/v1/canvases/${id}/preview`, { method: 'POST', body: JSON.stringify({ revision, output_node_id: outputNodeId }) }),
  previewContext: (body: Record<string, unknown>) => request<any>('/api/v1/contexts/preview', { method: 'POST', body: JSON.stringify(body) }),
  commitContext: (body: Record<string, unknown>) => request<any>('/api/v1/contexts/commit', { method: 'POST', body: JSON.stringify(body) }),
  tags: (params: Record<string, string | number | boolean | undefined> = {}) => request<any[]>(`/api/v1/tags${qs(params)}`),
  createTag: (body: Record<string, unknown>) => request<any>('/api/v1/tags', { method: 'POST', body: JSON.stringify(body) }),
  objectTags: (objectType: 'task' | 'memory', objectId: string) =>
    request<any[]>(`/api/v1/tags/bindings${qs({ object_type: objectType, object_id: objectId })}`),
  suggestTags: (body: Record<string, unknown>) => request<any>('/api/v1/tags/suggest', { method: 'POST', body: JSON.stringify(body) }),
  reviewTag: (body: Record<string, unknown>) => request<any>('/api/v1/tags/review', { method: 'POST', body: JSON.stringify(body) }),
  searchObjects: (params: Record<string, string | number | boolean | undefined> = {}) =>
    request<any>(`/api/v1/search/objects${qs(params)}`),
  policies: () => request<any>('/api/v1/settings/policies'),
  savePolicies: (body: Record<string, unknown>) => request<any>('/api/v1/settings/policies', { method: 'PUT', body: JSON.stringify(body) }),
  llmStatus: () => request<any>('/api/v1/llm/status'),
  validateLlm: () => request<any>('/api/v1/llm/validate', { method: 'POST', body: JSON.stringify({}) }),
  dailyReport: () => request<any>('/api/v1/reports/daily'),
  weeklyReport: () => request<any>('/api/v1/reports/weekly'),
  usageReport: () => request<any>('/api/v1/reports/usage'),
  search: (query: string) => request<any>(`/api/v1/search?q=${encodeURIComponent(query)}`)
}
