import { useMemo, useState } from "react";

const requirements = [
  { name: "Gemini", env: "GEMINI_API_KEY", purpose: "Roteiros, planejamento, títulos e revisão textual", state: "existing" },
  { name: "YouTube Data API v3", env: "YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN", purpose: "OAuth e upload dos vídeos, playlists e metadados", state: "missing" },
  { name: "YouTube Analytics API", env: "YOUTUBE_ANALYTICS_ENABLED", purpose: "Visualizações, retenção e receita quando o canal liberar", state: "missing" },
  { name: "Render Worker + Redis", env: "REDIS_URL", purpose: "Fila de renderização e publicação agendada", state: "existing" },
  { name: "Supabase", env: "DATABASE_URL + SUPABASE_URL + SUPABASE_SECRET_KEY", purpose: "Projetos, roteiros, arquivos, histórico e métricas", state: "existing" },
  { name: "Renderização de vídeo", env: "FFMPEG_BIN (ou FFmpeg no worker)", purpose: "Montagem de vídeo, áudio, legendas e thumbnails", state: "verify" },
  { name: "Armazenamento de mídia", env: "MEDIA_STORAGE_BUCKET + credenciais do storage", purpose: "Guardar arquivos grandes e entregar ao worker", state: "verify" },
];

const statusLabel = { existing: "Já previsto no projeto", missing: "Falta configurar", verify: "Verificar no ambiente" };

export default function KidsStudio({ jobs = [], integrations = [], online = false, onRefresh }) {
  const [tab, setTab] = useState("overview");
  const [idea, setIdea] = useState("");
  const [format, setFormat] = useState("long");
  const [language, setLanguage] = useState("pt-BR");
  const [frequency, setFrequency] = useState("1 long + 1 short/dia");
  const [notice, setNotice] = useState("");
  const activeJobs = useMemo(() => jobs.filter(j => ["pending","running","retrying"].includes(j.status)), [jobs]);
  const doneJobs = useMemo(() => jobs.filter(j => j.status === "completed"), [jobs]);

  const submitIdea = (event) => {
    event.preventDefault();
    setNotice("Briefing preparado. A API de produção de vídeo ainda precisa ser implementada; nenhum vídeo foi criado ou publicado.");
  };

  return <section className="page kids-studio">
    <div className="page-intro">
      <span className="kicker violet">WET / CONTENT AUTOMATION</span>
      <h2>Kids Studio</h2>
      <p>Central privada para planejar, produzir, revisar e publicar vídeos originais no YouTube.</p>
    </div>
    <div className="metric-grid">
      <div className="metric"><span>Backend</span><strong>{online ? "Conectado" : "Sem confirmação"}</strong></div>
      <div className="metric"><span>Jobs ativos</span><strong>{activeJobs.length}</strong></div>
      <div className="metric"><span>Jobs concluídos</span><strong>{doneJobs.length}</strong></div>
      <div className="metric"><span>Integrações reportadas</span><strong>{integrations.length}</strong></div>
    </div>
    <div className="kids-tabs">
      { [["overview","Visão geral"],["factory","Briefing de vídeo"],["agents","Esteira de agentes"],["requirements","APIs e Secrets"],["activity","Atividades"]].map(([id,label]) =>
        <button key={id} className={tab===id ? "selected" : ""} onClick={()=>setTab(id)}>{label}</button>
      )}
    </div>
    {tab === "overview" && <div className="two-col">
      <article className="panel"><span className="kicker violet">PIPELINE</span><h3>Da ideia ao canal</h3><div className="kids-pipeline">{["Pesquisa de pauta","Roteiro original","Personagens e cenas","Narração e trilha","Renderização","Auditoria de qualidade","Aprovação/publicação","Analytics"].map((x,i)=><div key={x}><b>{String(i+1).padStart(2,"0")}</b>{x}</div>)}</div></article>
      <article className="panel"><span className="kicker violet">POLÍTICA DE OPERAÇÃO</span><h3>Produção em escala com controle</h3><p>Prioridade para histórias originais, personagens consistentes e valor educativo. O sistema não deve gerar variações mínimas em massa, reutilizar obras protegidas ou publicar sem verificar direitos e classificação de público.</p><p>Uploads, gastos e publicação ficam bloqueados até credenciais, quotas, auditoria e aprovação inicial estarem validadas.</p></article>
    </div>}
    {tab === "factory" && <form className="panel factory-form" onSubmit={submitIdea}>
      <h3>Preparar novo vídeo</h3>
      <label>Ideia ou tema<textarea value={idea} onChange={e=>setIdea(e.target.value)} minLength={8} required placeholder="Ex.: uma capivara ensina as crianças a reconhecer formas e cores numa aventura na floresta."/></label>
      <div className="two-col">
        <label>Formato<select value={format} onChange={e=>setFormat(e.target.value)}><option value="long">Episódio longo</option><option value="short">Short</option><option value="series">Série de episódios</option></select></label>
        <label>Idioma<select value={language} onChange={e=>setLanguage(e.target.value)}><option value="pt-BR">Português</option><option value="es">Espanhol</option><option value="en">Inglês</option></select></label>
      </div>
      <label>Ritmo pretendido<select value={frequency} onChange={e=>setFrequency(e.target.value)}><option>1 long + 1 short/dia</option><option>2 long + 2 shorts/dia</option><option>Somente após teste de capacidade</option></select></label>
      <button className="primary" type="submit">Validar briefing</button>
      {notice && <p className="panel-note" role="status">{notice}</p>}
      <small>Por enquanto este formulário valida o briefing localmente. A geração real depende da implementação do pipeline de mídia e das integrações listadas em APIs e Secrets.</small>
    </form>}
    {tab === "agents" && <div className="agent-grid">{[
      ["Radar de tendências","Pesquisa temas e oportunidades sem copiar concorrentes."],
      ["Roteirista","Escreve histórias originais adequadas à faixa etária."],
      ["Diretor criativo","Define personagens, cenários e continuidade visual."],
      ["Produtor de áudio","Narração e música original/licenciada."],
      ["Editor","Monta cenas, áudio, legendas e exporta o vídeo."],
      ["Auditor","Confere qualidade, segurança infantil, direitos e metadados."],
      ["Publicador","Agenda e envia após autorização e validação do canal."],
      ["Analista","Mede retenção, visualizações e RPM confirmado."]
    ].map(([name,desc])=><article className="agent" key={name}><b>✦</b><div><strong>{name}</strong><p>{desc}</p></div><span className="agent-state">A definir</span></article>)}</div>}
    {tab === "requirements" && <div className="panel">
      <h3>Mapa de integrações</h3><p>Não cole valores de Secrets no chat nem no frontend. Configure somente no painel de Environment do serviço correspondente no Render.</p>
      {requirements.map(item=><div className="kids-requirement" key={item.name}><div><strong>{item.name}</strong><p>{item.purpose}</p><code>{item.env}</code></div><span className={"requirement-state "+item.state}>{statusLabel[item.state]}</span></div>)}
      <div className="panel-note">Os itens “já previsto” foram identificados no código/configuração do repositório; isso não comprova que estejam configurados ou operacionais no Render.</div>
    </div>}
    {tab === "activity" && <div className="panel"><div className="section-heading"><div><h3>Atividades do worker</h3><p className="panel-note">Jobs atualmente retornados pela API geral do Hermes; ainda não são jobs específicos de vídeo.</p></div><button className="text-button" onClick={onRefresh}>Atualizar</button></div>{jobs.length ? jobs.map(job=><article className="job" key={job.id}><div className={"job-icon "+job.status}>▶</div><div className="job-main"><strong>{job.job_type || "Tarefa"}</strong><p>{job.id}</p></div><span className={"job-status "+job.status}>{job.status}</span></article>) : <p className="panel-note">Nenhuma atividade retornada.</p>}</div>}
  </section>;
}
