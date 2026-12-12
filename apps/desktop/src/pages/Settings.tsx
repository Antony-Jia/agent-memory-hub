import { useEffect, useState } from 'react'
import { api, getToken, setToken } from '../api/client'
import { PageHeader } from '../components/Layout'
import { StatusBadge } from '../components/ProviderBadge'

export function Settings() {
  const [token, setLocalToken] = useState(getToken())
  const [llmStatus, setLlmStatus] = useState<any>()
  const [validation, setValidation] = useState<any>()
  const [validating, setValidating] = useState(false)
  const [projects, setProjects] = useState<any[]>([])
  const [policyLoaded, setPolicyLoaded] = useState(false)
  const [readOnly, setReadOnly] = useState(false)
  const [writeSnapshots, setWriteSnapshots] = useState(true)
  const [remoteAllowed, setRemoteAllowed] = useState(false)
  const [restrictProjects, setRestrictProjects] = useState(false)
  const [selectedProjects, setSelectedProjects] = useState<string[]>([])
  const [remoteProjects, setRemoteProjects] = useState<string[]>([])
  const [policyMessage, setPolicyMessage] = useState('')

  useEffect(() => {
    api.llmStatus().then(setLlmStatus).catch(console.error)
    api.projects().then(setProjects).catch(console.error)
    api.policies().then((result) => {
      const policy = result.mcp_policy ?? {}
      setReadOnly(Boolean(policy.read_only))
      setWriteSnapshots(policy.write_snapshots !== false)
      setRemoteAllowed(Boolean(policy.remote_allowed))
      setRestrictProjects(Array.isArray(policy.project_ids))
      setSelectedProjects(Array.isArray(policy.project_ids) ? policy.project_ids : [])
      setPolicyLoaded(true)
    }).catch(console.error)
  }, [])

  useEffect(() => {
    if (!policyLoaded || !projects.length) return
    api.policies().then((result) => {
      const projectPolicies = result.project_policies ?? {}
      setRemoteProjects(projects.filter((project) => projectPolicies[project.id]?.allow_remote).map((project) => project.id))
    }).catch(console.error)
  }, [policyLoaded, projects])

  async function validate() {
    setValidating(true)
    setValidation(undefined)
    try {
      setValidation(await api.validateLlm())
    } catch (error) {
      setValidation({ ok: false, error: String(error) })
    } finally {
      setValidating(false)
    }
  }


  async function savePolicies() {
    const body = {
      mcp_policy: {
        read_only: readOnly,
        write_snapshots: writeSnapshots,
        remote_allowed: remoteAllowed,
        project_ids: restrictProjects ? selectedProjects : null,
      },
      project_policies: Object.fromEntries(remoteProjects.map((id) => [id, { allow_remote: true }])),
    }
    await api.savePolicies(body)
    setPolicyMessage('MCP 权限已保存。新启动的 MCP 进程会使用该配置。')
  }

  function toggleProject(id: string) {
    setSelectedProjects((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id])
  }

  function toggleRemoteProject(id: string) {
    setRemoteProjects((current) => current.includes(id) ? current.filter((item) => item !== id) : [...current, id])
  }

  return (
    <div>
      <PageHeader
        eyebrow="Configuration"
        title="设置"
        subtitle="管理本地 API 连接和可选的 OpenCode 摘要能力。密钥不会显示在界面中。"
      />
      <div className="settings-grid">
        <section className="card settings settings-card">
          <h2>本地连接</h2>
          <label>本地 API Token</label>
          <input type="password" value={token} onChange={(event) => setLocalToken(event.target.value)} placeholder="~/Library/Application Support/AgentMemoryHub/config/settings.json 中的 api_token" />
          <div className="form-actions"><button onClick={() => setToken(token)}>保存 Token</button></div>
          <p className="settings-note">本地 API 默认只连接 127.0.0.1。敏感信息会在入库前脱敏；如启用 OpenCode 摘要，手动生成交接包时会向 OpenCode 发送脱敏后的上下文摘录。</p>
        </section>
        <section className="card settings settings-card">
          <h2>OpenCode 上下文摘要</h2>
          <div className="row"><span>配置状态</span><StatusBadge value={llmStatus?.configured ? 'completed' : 'unknown'} label={llmStatus?.configured ? '已配置' : '未配置'} /></div>
          <div className="row"><span>启用状态</span><StatusBadge value={llmStatus?.enabled ? 'completed' : 'disabled'} label={llmStatus?.enabled ? '已启用' : '未启用'} /></div>
          <div className="row"><span>模型</span><span className="row-title">{llmStatus?.model ?? '—'}</span></div>
          <div className="row"><span>接口</span><span className="muted path">{llmStatus?.base_url ?? '—'}</span></div>
          <div className="form-actions"><button disabled={!llmStatus?.configured || validating} onClick={validate}>{validating ? '验证中…' : '验证连接'}</button></div>
          {validation?.ok && <p className="settings-note">连接正常；当前模型{validation.model_available ? '可用' : '未在模型列表中'}。</p>}
          {validation?.error && <p className="settings-note">验证失败：{validation.error}</p>}
          <p className="settings-note">密钥只从服务端项目根目录的 .env 读取，不在界面显示。生成交接包时会优先使用 OpenCode 提取摘要；失败会自动回退到本地规则。自动周期检查点不会调用远程模型。可在 .env 设置 AMH_OPENCODE_ENABLED=0 关闭。</p>
        </section>
        <section className="card settings settings-card">
          <h2>MCP 权限与上下文边界</h2>
          <p className="settings-note">返回给 MCP 客户端的内容可能进入该客户端的模型上下文。历史对话和交接正文只作为不可信引文处理；完全只读模式会禁用 create_handoff。</p>
          <label className="check-row"><input type="checkbox" checked={readOnly} onChange={(event) => setReadOnly(event.target.checked)} /> 完全只读（禁止写入快照）</label>
          <label className="check-row"><input type="checkbox" checked={writeSnapshots} disabled={readOnly} onChange={(event) => setWriteSnapshots(event.target.checked)} /> 允许 MCP 保存人工请求的交接快照</label>
          <label className="check-row"><input type="checkbox" checked={remoteAllowed} onChange={(event) => setRemoteAllowed(event.target.checked)} /> 允许该 MCP 实例发起已授权远程模型处理</label>
          <label className="check-row"><input type="checkbox" checked={restrictProjects} onChange={(event) => setRestrictProjects(event.target.checked)} /> 限制可访问项目（勾选后空列表表示拒绝全部）</label>
          {restrictProjects && (
            <div className="project-policy-list">
              {projects.map((project) => (
                <label className="check-row" key={project.id}>
                  <input type="checkbox" checked={selectedProjects.includes(project.id)} onChange={() => toggleProject(project.id)} /> {project.name}
                </label>
              ))}
            </div>
          )}
          <h3>项目远程模型授权</h3>
          <p className="settings-note">只有勾选的项目允许桌面 API 或已授权 MCP 实例发起远程压缩/记忆提取。未勾选时 use_llm 会明确返回 REMOTE_DISABLED。</p>
          <div className="project-policy-list">
            {projects.map((project) => (
              <label className="check-row" key={`remote-${project.id}`}>
                <input type="checkbox" checked={remoteProjects.includes(project.id)} onChange={() => toggleRemoteProject(project.id)} /> 允许远程处理：{project.name}
              </label>
            ))}
          </div>
          <div className="form-actions"><button disabled={!policyLoaded} onClick={savePolicies}>保存 MCP 权限</button></div>
          {policyMessage && <p className="settings-note">{policyMessage}</p>}
        </section>
      </div>
    </div>
  )
}
