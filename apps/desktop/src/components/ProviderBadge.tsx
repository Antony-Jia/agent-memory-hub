import type { ReactNode } from 'react'

export function providerKey(value?: string | null): string {
  const normalized = String(value ?? '').trim().toLowerCase().replace(/[^a-z0-9]+/g, '-')
  return normalized || 'unknown'
}

export function providerClass(value?: string | null, prefix = 'provider'): string {
  return `${prefix}-${providerKey(value)}`
}

export function ProviderBadge({ value, children }: { value?: string | null; children?: ReactNode }) {
  const label = children ?? value ?? 'unknown'
  return <span className={`badge provider-badge provider-${providerKey(value)}`}>{label}</span>
}

export function StatusBadge({ value, label }: { value?: string | null; label?: string }) {
  const key = providerKey(value)
  return <span className={`status-badge status-${key}`}>{label ?? value ?? 'unknown'}</span>
}
