export function navigateTo(page: string) {
  window.dispatchEvent(new CustomEvent('amh:navigate', { detail: page }))
}
