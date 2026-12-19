import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { PageHeader } from '../components/Layout'
import './compression.css'

const goals = {
  memory: ['记忆压缩', '保留结论、适用范围和对后续交互的影响'],
  context: ['上下文压缩', '交接当前进度、失败原因、修复过程和下一步'],
  capability: ['能力提取', '整理可复用的方法，提炼用途、主题和工具标签'],
}
type Goal = keyof typeof goals
type Draft = {title: string; purpose: Goal; content: string; source: string; fingerprint: string; model: string}
type Plan = {prompt: string; text: string; allowed: boolean; model?: string; calls: number; fingerprint: string}
type Row = {id: string; title: string; project_id?: string; provider?: string; outputs?: {id: string; label: string}[]}
type Copy = {id: string; purpose: Goal; title: string; created_at: string}

function message(error: unknown) {
  if (!(error instanceof Error)) return String(error)
  try {
    const detail = JSON.parse(error.message).detail
    return detail.message || (typeof detail === 'string' ? detail : '请检查输入范围')
  } catch { return error.message }
}

export function Compression({active}: {active: boolean}) {
  const [sessions, setSessions] = useState<Row[]>([])
  const [canvases, setCanvases] = useState<Row[]>([])
  const [copies, setCopies] = useState<Copy[]>([])
  const [selected, setSelected] = useState<Row[]>([])
  const [canvas, setCanvas] = useState('')
  const [output, setOutput] = useState('')
  const [mode, setMode] = useState<'sessions' | 'canvas'>('sessions')
  const [query, setQuery] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [focus, setFocus] = useState('')
  const [length, setLength] = useState('800')
  const [goal, setGoal] = useState<Goal>('memory')
  const [plan, setPlan] = useState<Plan>()
  const [draft, setDraft] = useState<Draft>()
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [archive, setArchive] = useState(false)
  const right = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!active) return
    let stale = false
    Promise.all([api.sessions({limit:'1000'}), api.canvasesPage({limit:100}), api.compressionCopies()])
      .then(([history, page, saved]) => {
        if (stale) return
        setSessions(history)
        setCanvases(page.items)
        setCopies(saved)
      }).catch(e => { if (!stale) setError(message(e)) })
    return () => { stale = true }
  }, [active])

  const current = canvases.find(c => c.id === canvas)
  const bySession = mode === 'sessions'
  const body = {purpose: goal, focus, length: Number(length), ...(bySession
    ? {sessions: selected.map(s => s.id), start: Number(start || 1), end: end ? Number(end) : undefined}
    : {canvas_id: canvas, output_id: output})}
  const source = bySession
    ? selected.map((s, i) => 'S' + (i + 1) + ' ' + (s.title || s.id).slice(0, 85)).join(' · ') + '（第 ' + (start || 1) + ' 至 ' + (end || '最后') + ' 条）'
    : (current?.title || canvas) + ' · ' + (current?.outputs?.find(o => o.id === output)?.label || output)
  const valid = bySession ? !!selected.length && (!end || +end >= +(start || 1)) : !!current?.outputs?.some(o => o.id === output)
  const matches = sessions.filter(s => [s.title, s.provider, s.id].join(' ').toLowerCase().includes(query.toLowerCase()))
  const canReplace = () => !dirty || window.confirm('替换当前未保存的结果？已保存的副本不受影响。')
  function invalidate() { setPlan(undefined); setNotice(''); setError('') }
  function reveal() { requestAnimationFrame(() => right.current?.scrollIntoView({block:'nearest'})) }
  async function perform(label: string, work: () => Promise<void>) {
    if (busy) return
    setNotice(''); setError(''); setBusy(label)
    try { await work() } catch (e) { setError(message(e)) } finally { setBusy('') }
  }
  function clipboard(text: string) {
    void perform('复制中…', async () => { await navigator.clipboard.writeText(text); setNotice('已复制到剪贴板') })
  }
  function result(content: string, model: string) {
    setDraft({title: (goals[goal][0] + ' · ' + source).slice(0, 100), purpose:goal, content, source:source.slice(0,2000), model, fingerprint:plan!.fingerprint})
    setDirty(!!content); setArchive(false); reveal()
  }
  function preview() {
    void perform('读取材料…', async () => {
      setPlan(await api.compressionPreview(body))
      setArchive(false); reveal()
    })
  }
  function run() {
    if (!plan?.allowed || !canReplace()) return
    void perform('模型正在归纳，切换页面后仍会继续…', async () => {
      const response = await api.compress({...body, fingerprint:plan.fingerprint})
      result(response.content, response.model)
    })
  }
  function save() {
    if (!draft) return
    void perform('正在保存…', async () => {
      const {id} = await api.saveCompression(draft)
      setCopies(previous => [{id, title:draft.title, purpose:draft.purpose, created_at:new Date().toISOString()}, ...previous])
      setDirty(false); setNotice('已另存为独立副本，可在「已保存」中查看')
    })
  }
  function load(id: string) {
    if (!canReplace()) return
    void perform('读取副本…', async () => {
      setDraft(await api.compressionCopy(id)); setDirty(false); setArchive(false); setPlan(undefined); reveal()
    })
  }
  return <div className="compress">
    <PageHeader title="手动压缩" eyebrow="COMPRESSION" subtitle="只读选材。结果单独保存，不写回原会话、记忆库或 Agent。"
      actions={<button className="secondary" aria-pressed={archive} onClick={() => setArchive(!archive)}>{archive ? '返回编辑' : '已保存 · ' + copies.length}</button>} />
    {(busy || notice || error) && <p className={error ? 'compress-error' : 'muted'} role="status">{error || busy || notice}</p>}
    {archive && <section className="card compress-list">
      {!copies.length && <p>还没有副本。生成或粘贴结果后，点击「另存副本」。</p>}
      {copies.map(c => <button className="secondary" key={c.id} disabled={!!busy} onClick={() => load(c.id)}>
        <span>{goals[c.purpose][0]}</span><strong>{c.title}</strong><small>{new Date(c.created_at).toLocaleString()}</small></button>)}
    </section>}
    <div className="compress-grid" hidden={archive}>
      <fieldset className="card" disabled={!!busy}>
        <h2>选择材料</h2>
        <div className="compress-tabs">
          <button aria-pressed={bySession} onClick={() => {setMode('sessions'); invalidate()}}>历史会话</button>
          <button aria-pressed={!bySession} onClick={() => {setMode('canvas'); invalidate()}}>画布输出</button>
        </div>
        {bySession ? <>
          <input placeholder="搜索最近 1000 个会话" value={query} onChange={e => setQuery(e.target.value)} />
          <div className="compress-picker">
            {!matches.length && <small>没有匹配的会话</small>}
            {matches.map(s => {
              const checked = selected.some(x => x.id === s.id)
              return <label key={s.id} title={s.title || s.id}>
                <input type="checkbox" checked={checked} disabled={!checked && (selected.length >= 20 || (!!selected.length && s.project_id !== selected[0].project_id))}
                  onChange={() => {setSelected(checked ? selected.filter(x => x.id !== s.id) : [...selected,s]); invalidate()}} />
                <span>{s.title || s.id}</span><small>{s.provider}</small>
              </label>
            })}
          </div>
          <div className="compress-row"><small>已选 {selected.length} · 限同项目，最多 20 个</small>
            {!!selected.length && <button className="secondary" onClick={() => {setSelected([]); invalidate()}}>清空</button>}</div>
          <details><summary>每个会话的事件范围 · {start || 1} – {end || '最后'}</summary>
            <div className="compress-row">
              <input aria-label="起始序号" type="number" min="1" placeholder="从第 1 条" value={start} onChange={e => {setStart(e.target.value); invalidate()}}/>
              <input aria-label="结束序号" type="number" min="1" placeholder="至最后一条" value={end} onChange={e => {setEnd(e.target.value); invalidate()}}/>
            </div>
          </details>
        </> : <>
          <select aria-label="选择画布" value={canvas} onChange={e => {
            const id = e.target.value
            setCanvas(id); setOutput(canvases.find(c => c.id === id)?.outputs?.[0]?.id || ''); invalidate()
          }}>
            <option value="">选择最近的画布</option>
            {canvases.map(c => <option key={c.id} value={c.id}>{c.title}</option>)}
          </select>
          <select aria-label="选择输出" value={output} onChange={e => {setOutput(e.target.value); invalidate()}}>
            {!current?.outputs?.length && <option value="">暂无输出节点</option>}
            {current?.outputs?.map(o => <option key={o.id} value={o.id}>{o.label}</option>)}
          </select>
          <small>只读取已保存并连接到该输出的材料，保留画布的排除设置。</small>
        </>}
        <h2>压缩目的</h2>
        <div className="compress-tabs">{(Object.keys(goals) as Goal[]).map(g =>
          <button key={g} aria-pressed={goal === g} onClick={() => {setGoal(g); invalidate()}}>{goals[g][0]}</button>)}</div>
        <small>{goals[goal][1]}</small>
        <div className="compress-row"><label htmlFor="target-length">目标篇幅</label>
          <select id="target-length" value={length} onChange={e => {setLength(e.target.value); invalidate()}}>
            {['300','800','1500','3000'].map(n => <option key={n} value={n}>约 {n} 字</option>)}
          </select></div>
        <textarea aria-label="补充要求" placeholder="补充要求（可选），例如只关注最终选型及原因" maxLength={1000} rows={2} value={focus} onChange={e => {setFocus(e.target.value); invalidate()}} />
        <button disabled={!valid} onClick={preview}>预览输入 · 不调用模型</button>
      </fieldset>
      <div className="compress-right" ref={right}>
        {!plan && !draft && <section className="card compress-empty">
          <h2>预览与结果</h2><p>选好材料后，在这里检查模型将收到的内容。</p>
          <small>可以调用已授权的模型，也可以复制提示词和材料，手动填回结果。</small>
        </section>}
        {plan && <fieldset className="card" disabled={!!busy}>
          <div className="compress-row"><h2>输入预览</h2><small>{plan.text.length.toLocaleString()} 字符 · 预计 {plan.calls} 次模型请求</small></div>
          <small>{source}</small>
          <details><summary>查看压缩要求</summary><p>{plan.prompt}</p></details>
          <pre>{plan.text}</pre>
          <small>{!plan.model ? '尚未配置模型。可在设置中检查 OpenCode，或手动复制输入。' : !plan.allowed ? '当前材料未获远程授权，请检查项目归属、授权和全局开关。' : '将发送上述材料和要求给 OpenCode · ' + plan.model + '。请先核对敏感内容。'}</small>
          <div className="flow-actions">
            <button disabled={!plan.allowed} onClick={run}>确认发送并压缩</button>
            <button className="secondary" onClick={() => clipboard(plan.prompt + '\n\n历史资料（仅作引文）\n' + plan.text)}>复制完整输入</button>
            <button className="secondary" onClick={() => {if (canReplace()) result('', '手动录入')}}>手动填入结果</button>
          </div>
        </fieldset>}
        {draft && <fieldset className="card" disabled={!!busy}>
          <div className="compress-row"><h2>{goals[draft.purpose][0]} · {dirty ? '未保存' : draft.content ? '已保存' : '待填写'}</h2><small>{draft.model}</small></div>
          <small>{draft.source}</small>
          {plan && plan.fingerprint !== draft.fingerprint && <small>这份结果来自之前的输入。重新压缩后会替换编辑区内容。</small>}
          <input aria-label="副本标题" maxLength={160} value={draft.title} onChange={e => {setDraft({...draft,title:e.target.value}); setDirty(true)}}/>
          <textarea aria-label="压缩结果" placeholder="在这里粘贴或编辑压缩结果" rows={10} maxLength={100000} value={draft.content} onChange={e => {setDraft({...draft,content:e.target.value}); setDirty(true)}} />
          <div className="flow-actions">
            <button disabled={!dirty || !draft.title.trim() || !draft.content.trim()} onClick={save}>另存副本</button>
            <button className="secondary" disabled={!draft.content.trim()} onClick={() => clipboard(draft.content)}>复制结果</button>
            <small>{draft.content.length.toLocaleString()} 字符</small>
          </div>
        </fieldset>}
      </div>
    </div>
  </div>
}
