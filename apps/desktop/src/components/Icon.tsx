const paths = {
  Dashboard: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  History: 'M3 5v5h5 M3 10a9 9 0 1 1 1 7 M12 7v5l3 2',
  Tasks: 'M20 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h10 M8 11l4 4 9-11',
  Memories: 'M12 2 2 7l10 5 10-5z M2 12l10 5 10-5 M2 17l10 5 10-5',
  Compression: 'M4 3h16M4 21h16M12 3v7m-4-4 4 4 4-4M12 21v-7m-4 4 4-4 4 4',
  Canvas: 'M3 3h7v6H3z M14 15h7v6h-7z M10 6h5q3 0 3 3v6 M6 9v6q0 3 3 3h5',
  Handoffs: 'M3 7h17l-4-4 M21 17H4l4 4',
  Reports: 'M4 20v-7 M12 20V4 M20 20V9',
  Sources: 'M3 6a9 3.5 0 1 0 18 0a9 3.5 0 1 0-18 0v12a9 3.5 0 0 0 18 0V6 M3 12a9 3.5 0 0 0 18 0',
  Settings: 'M3 7h4m6 0h8M3 17h9m6 0h3M7 7a3 3 0 1 0 6 0a3 3 0 1 0-6 0M12 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0',
  sun: 'M7 12a5 5 0 1 0 10 0a5 5 0 1 0-10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  moon: 'M21 14A9.3 9.3 0 0 1 10 3a9.2 9.2 0 1 0 11 11Z',
  shield: 'M12 2 4 5v6q0 7 8 11 8-4 8-11V5z M9 12l2 2 4-4',
  save: 'M4 15v5h16v-5M12 3v12m-5-5 5 5 5-5',
  refresh: 'M20 4v6h-6M4 20v-6h6M20 10A8.3 8.3 0 0 0 5 7M4 14a8.3 8.3 0 0 0 15 3',
  chat: 'M3 6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H9l-6 3z M8 9h8m-8 4h5',
  pulse: 'M2 12h5l3-9 4 18 3-9h5',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  inbox: 'M3 13l4-9h10l4 9v7H3zM3 13h5l2 3h4l2-3h5',
}

export type IconName = keyof typeof paths

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>
}
