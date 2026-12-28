import { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { call, diagnose } from "./api.js";
import "./style.css";
import "./diagnostics.css";
import LowTicketFactory from "./views/LowTicketFactory.jsx";
import VideoFactory from "./views/VideoFactory.jsx";
import VideoGuide from "./views/VideoGuide.jsx";

const NAV = [
  ["⌂", "Início"], ["✦", "Hermes"], ["⌁", "Radar"], ["⚗", "Fábrica"], ["◈", "Produtos"], ["▣", "Pedidos"],
  ["▣", "Studio"], ["▧", "Vídeos"], ["▤", "Guia de Vídeos"], ["↗", "Publicação"], ["$", "Vendas"], ["◌", "Analytics"], ["◇", "Experimentos"], ["$", "Low-Ticket"],
  ["◎", "Agentes"], ["⟳", "Automação"], ["⌘", "Integrações"], ["≡", "Logs"], ["◈", "WET • Guia Mestre"], ["▤", "Jobs"]
];

const DEFAULT_RADAR = { demand: 80, competition: 45, differentiation: 75, production_difficulty: 35, pricing_potential: 70, audience_clarity: 85 };

function App() {
  const [view, setView] = useState("Início");
  const [products, setProducts] = useState([]);
  const [services, setServices] = useState([]);
  const [factoryStatus, setFactoryStatus] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [integrations, setIntegrations] = useState([]);
  const [dashboard, setDashboard] = useState({});
  const [selected, setSelected] = useState(null);
  const [notice, setNotice] = useState("");
  const [online, setOnline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [diagnostics, setDiagnostics] = useState(null);
  const [topic, setTopic] = useState("");
  const [chat, setChat] = useState([]);
  const [chatInput, setChatInput] = useState("");
  const [radar, setRadar] = useState(null);
  const [sales, setSales] = useState(null);
  const [serviceOrders, setServiceOrders] = useState([]);
  const [analytics, setAnalytics] = useState(null);

  const refresh = async () => {
    setBusy(true);
    const health = await safeCall("/health");
    setOnline(Boolean(health?.status === "ok"));
    const results = await Promise.all([
      safeCall("/api/v1/dashboard"), safeCall("/api/v1/products"), safeCall("/api/v1/jobs"), safeCall("/api/v1/integrations"),
      safeCall("/api/v1/services"), safeCall("/api/v1/factory/status")
    ]);
    if (results[0]) setDashboard(results[0]);
    if (Array.isArray(results[1])) setProducts(results[1]);
    if (Array.isArray(results[2])) setJobs(results[2]);
    if (Array.isArray(results[3])) setIntegrations(results[3]);
    if (Array.isArray(results[4])) setServices(results[4]);
    if (results[5]) setFactoryStatus(results[5]);
    setBusy(false);
  };

  const safeCall = async (path, options) => {
    try { return await call(path, options); }
    catch (error) { if (path === "/health") setNotice(error.message); return null; }
  };

  useEffect(() => {
    localStorage.removeItem("hermes_api_key");
    refresh();
    const timer = setInterval(refresh, 10000);
    return () => clearInterval(timer);
  }, []);

  const action = async (fn, success = "") => {
    setBusy(true);
    try { const result = await fn(); if (success) setNotice(success); return result; }
    catch (error) { setNotice(error.message); return null; }
    finally { await refresh(); setBusy(false); }
  };

  const createProduct = async (event) => {
    event.preventDefault();
    if (!topic.trim()) return;
    const product = await action(() => call("/api/v1/factory/products/draft", {
      method: "POST",
      body: JSON.stringify({ topic: topic.trim() })
    }), "Rascunho salvo sem IA, sem job e sem consumo de créditos. O conteúdo ainda não foi produzido.");
    if (product) { setSelected(product); setTopic(""); setView("Produtos"); }
  };

  const createService = async (payload) => action(() => call("/api/v1/factory/services/draft", {
    method: "POST",
    body: JSON.stringify(payload)
  }), "Serviço registrado como candidato. Ainda não foi publicado nem oferecido a clientes.");

  const sendChat = async (event) => {
    event.preventDefault();
    const text = chatInput.trim();
    if (!text) return;
    setChat(items => [...items, { role: "user", text }]);
    setChatInput("");
    const result = await action(() => call("/api/v1/chat", {
      method: "POST", body: JSON.stringify({ message: text })
    }));
    if (result) setChat(items => [...items, { role: "assistant", text: result.response, meta: `${result.provider || "AI"} · ${result.model || "modelo"}` }]);
  };

  const runDiagnostics = async () => setDiagnostics(await diagnose());
  const selectProduct = product => { setSelected(product); setView("Studio"); };
  const loadSales = () => action(() => call("/api/v1/sales"), "Vendas atualizadas.").then(setSales);
  const loadServiceOrders = async () => {
    try { const result = await call("/api/v1/service-orders"); setServiceOrders(Array.isArray(result?.items) ? result.items : []); setNotice(""); }
    catch (error) { setNotice("Pedidos indisponíveis: " + error.message); }
  };
  const transitionServiceOrder = async (orderId, payload) => {
    try { await call(`/api/v1/service-orders/${orderId}/transition`, { method: "POST", body: JSON.stringify(payload) }); setNotice("Etapa do pedido registrada."); await loadServiceOrders(); }
    catch (error) { setNotice("Etapa não avançada: " + error.message); }
  };
  const loadAnalytics = () => action(() => call("/api/v1/analytics"), "Analytics atualizado.").then(setAnalytics);

  return <div className="shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark">H</div><div><strong>HERMES</strong><span>PRO / COMMAND CENTER</span></div></div>
      <div className="live-pill"><i className={online ? "online" : "offline"}></i>{online ? "SISTEMA ONLINE" : "API OFFLINE"}</div>
      <nav>{NAV.map(([icon, label]) => <button key={label} className={view === label ? "selected" : ""} onClick={() => setView(label)}><b>{icon}</b>{label}</button>)}</nav>
      <div className="sidebar-foot"><span>LIVE OPS • REAL DATA</span><button onClick={refresh}>↻ Atualizar</button></div>
    </aside>
    <main className="main">
      <header className="topbar"><div><span className="kicker">HERMES PRO / MONEY OPERATIONS</span><h1>{view}</h1></div><div className="top-actions"><span className="api-label"><i className={online ? "online" : "offline"}></i>{online ? "Backend conectado" : "Backend indisponível"}</span><button className="icon-button" onClick={runDiagnostics}>⌁</button><button className="icon-button" onClick={refresh}>↻</button><button className="avatar">W</button></div></header>
      {notice && <div className="notice">{notice}<button onClick={() => setNotice("")}>×</button></div>}
      {busy && <div className="loading-line"><i /> sincronizando dados reais…</div>}
      {view === "Início" && <Home dashboard={dashboard} products={products} jobs={jobs} go={setView} select={selectProduct} diagnostics={diagnostics} runDiagnostics={runDiagnostics} />}
      {view === "Hermes" && <ChatView chat={chat} input={chatInput} setInput={setChatInput} send={sendChat} />}
      {view === "Radar" && <RadarView data={radar} run={() => action(() => call("/api/v1/radar", { method: "POST", body: JSON.stringify(DEFAULT_RADAR) }), "Radar analisado.").then(setRadar)} />}
      {view === "Fábrica" && <Factory topic={topic} setTopic={setTopic} submit={createProduct} products={products} services={services} createService={createService} factoryStatus={factoryStatus} action={action} /> }
      {view === "Produtos" && <Products items={products} select={selectProduct} />}
      {view === "Jobs" && <Jobs jobs={jobs} products={products} action={action} />}
      {view === "Studio" && <Studio product={selected || products[0]} notify={setNotice} refresh={refresh} />}
      {view === "Vídeos" && <VideoFactory />}
      {view === "Guia de Vídeos" && <VideoGuide />}
      {view === "Publicação" && <Publish product={selected || products[0]} integrations={integrations} refresh={refresh} notify={setNotice} />}
      {view === "Vendas" && <SalesView data={sales} load={loadSales} />}
      {view === "Pedidos" && <ServiceOrdersView orders={serviceOrders} load={loadServiceOrders} transition={transitionServiceOrder} />}
      {view === "Analytics" && <AnalyticsView data={analytics} load={loadAnalytics} />}
      {view === "Experimentos" && <Experiments products={products} radar={radar} />}
      {view === "Low-Ticket" && <LowTicketFactory />}
      {view === "Agentes" && <Agents />}
      {view === "Automação" && <Automation jobs={jobs} />}
      {view === "Integrações" && <Integrations items={integrations} diagnostics={diagnostics} runDiagnostics={runDiagnostics} />}
      {view === "Logs" && <Logs jobs={jobs} />}
      {view === "WET • Guia Mestre" && <WETGuide />}
    </main>
  </div>;
}


const K = ({ children }) => <span className="kicker violet">{children}</span>;
const Button = ({ children, onClick, primary = false, type = "button", disabled = false }) => <button type={type} disabled={disabled} className={primary ? "primary" : "text-button"} onClick={onClick}>{children}</button>;
const Page = ({ title, sub, children }) => <section className="page"><div className="page-intro"><K>HERMES PRO</K><h2>{title}</h2><p>{sub}</p></div>{children}</section>;
const Empty = ({ text }) => <div className="panel empty">{text}</div>;

function Home({ dashboard, products, jobs, go, select, diagnostics, runDiagnostics }) {
  return <Page title="Command Center" sub="Operação comercial ligada ao backend real.">
    <section className="hero"><div><K>LIVE PRODUCT ENGINE</K><h2>Ideia → produto → venda.</h2><p>O Hermes não inventa métricas nem estados de publicação.</p><Button primary onClick={() => go("Fábrica")}>＋ Criar produto</Button></div><div className="hero-orbit"><div className="orbit-center">H<span>AI</span></div><div className="orbit-dot dot-one">✦</div><div className="orbit-dot dot-two">↗</div><div className="orbit-dot dot-three">$</div></div></section>
    <div className="metric-grid"><Metric label="Produtos" value={dashboard.products ?? 0}/><Metric label="Jobs ativos" value={dashboard.active_jobs ?? 0}/><Metric label="Concluídos" value={dashboard.completed_products ?? 0}/><Metric label="Vendas" value={dashboard.sales ?? 0}/></div>
    <div className="section-heading"><div><K>SISTEMA</K><h3>Conectividade</h3></div><Button onClick={runDiagnostics}>Diagnosticar agora</Button></div>
    <DiagnosticsPanel data={diagnostics} />
    <div className="section-heading"><div><K>PIPELINE</K><h3>Esteira</h3></div><Button onClick={() => go("Jobs")}>Abrir Jobs →</Button></div>
    <div className="panel process-panel"><div className="loop">{["Radar", "Estratégia", "Conteúdo", "Quality", "Studio", "Oferta", "Hotmart"].map((x, i) => <div className="step" key={x}><b>{i + 1}</b><span>{x}</span></div>)}</div><p className="panel-note">{jobs.length} jobs persistidos.</p></div>
    <div className="section-heading"><div><K>CATÁLOGO</K><h3>Produtos recentes</h3></div><Button onClick={() => go("Produtos")}>Abrir →</Button></div>
    <div className="product-row">{products.slice(0, 3).map(p => <ProductCard key={p.id} p={p} onClick={() => select(p)} />)}</div>
  </Page>;
}
function Metric({ label, value }) { return <article className="metric"><span>{label}</span><strong>{value}</strong><small>estado persistido</small></article>; }
function Factory({ topic, setTopic, submit, products = [], services = [], createService, factoryStatus, action }) {
  const [coverProductId, setCoverProductId] = useState("");
  const [serviceTitle, setServiceTitle] = useState("");
  const [serviceBriefing, setServiceBriefing] = useState("");
  const [serviceHours, setServiceHours] = useState("");
  const [serviceValue, setServiceValue] = useState("");
  const [serviceCost, setServiceCost] = useState("");
  const aiAllowed = factoryStatus?.ai_generation_allowed_by_budget === true;
  const coverProduct = products.find(item => item.id === coverProductId) || products.find(item => item.metadata?.content_data && !item.metadata?.artifact_paths?.cover);
  const coverUrl = coverProduct?.metadata?.artifacts?.cover || coverProduct?.metadata?.cover_url;
  const hasCoverPath = Boolean(coverProduct?.metadata?.artifact_paths?.cover?.path);
  const generateCover = () => coverProduct && aiAllowed && action(() => call("/api/v1/products/" + coverProduct.id + "/cover" + (hasCoverPath ? "?force=true" : ""), { method: "POST" }), "Capa gerada, validada e salva.");
  const rebuild = () => coverProduct && aiAllowed && action(() => call("/api/v1/products/" + coverProduct.id + "/rebuild-existing", { method: "POST" }), "Reconstrução enfileirada; o conteúdo existente será validado antes.");
  const saveService = async (event) => {
    event.preventDefault();
    if (!serviceTitle.trim()) return;
    const result = await createService({
      title: serviceTitle.trim(),
      briefing: serviceBriefing.trim(),
      estimated_hours: serviceHours || null,
      estimated_value: serviceValue || null,
      estimated_cost: serviceCost || null
    });
    if (result) {
      setServiceTitle(""); setServiceBriefing(""); setServiceHours(""); setServiceValue(""); setServiceCost("");
    }
  };
  return <Page title="Fábrica de Produtos e Serviços" sub="Rascunhos operacionais sem IA; geração automática e publicação continuam protegidas por orçamento e aprovação.">
    <div className="metric-grid">
      <Metric label="Produtos cadastrados" value={products.length} />
      <Metric label="Serviços cadastrados" value={services.length} />
      <Metric label="Modo sem IA" value="ATIVO" />
      <Metric label="Geração por IA" value={aiAllowed ? "ORÇAMENTO OK" : "BLOQUEADA"} />
    </div>
    {!aiAllowed && <div className="notice" role="status">Orçamento de IA zerado ou indisponível. A fábrica permite cadastrar e organizar rascunhos, mas não vai chamar modelos, gerar capas por IA ou iniciar produção automática.</div>}
    <form className="factory-form" onSubmit={submit}>
      <label>Tema / ideia do produto<textarea value={topic} onChange={e => setTopic(e.target.value)} minLength="3" required placeholder="Ex.: guia prático de gestão de estoque para pequenos negócios" /></label>
      <div className="form-footer"><span>Cadastro de briefing · sem job automático · sem IA</span><Button primary type="submit">Salvar rascunho do produto ↗</Button></div>
    </form>
    <div className="pipeline">{["IDEIA", "BRIEFING", "REVISÃO", "CONTEÚDO", "CAPA", "PDF/DOCX", "AUDITORIA", "APROVAÇÃO"].map((x, i) => <span key={x}>{i ? "→ " : ""}{x}</span>)}</div>
    <section className="panel" style={{ marginTop: 20 }}>
      <span className="kicker">FÁBRICA DE SERVIÇOS · MODO SEM IA</span><h3>Cadastrar um serviço</h3>
      <form className="factory-form" onSubmit={saveService}>
        <label>Nome do serviço<input value={serviceTitle} onChange={e => setServiceTitle(e.target.value)} minLength="3" maxLength="180" required placeholder="Ex.: configuração de automação de atendimento" /></label>
        <label>Escopo / briefing<textarea value={serviceBriefing} onChange={e => setServiceBriefing(e.target.value)} maxLength="4000" placeholder="Descreva entregáveis, limites, prazo e o que o cliente precisa fornecer." /></label>
        <div className="form-grid">
          <label>Horas estimadas<input type="number" min="0" step="0.5" value={serviceHours} onChange={e => setServiceHours(e.target.value)} placeholder="Ex.: 4" /></label>
          <label>Valor estimado (R$)<input type="number" min="0" step="0.01" value={serviceValue} onChange={e => setServiceValue(e.target.value)} placeholder="Ex.: 250" /></label>
          <label>Custo estimado (R$)<input type="number" min="0" step="0.01" value={serviceCost} onChange={e => setServiceCost(e.target.value)} placeholder="Ex.: 30" /></label>
        </div>
        <div className="form-footer"><span>Fica como candidato; não cria checkout nem publica.</span><Button primary type="submit" disabled={!serviceTitle.trim()}>Salvar serviço ↗</Button></div>
      </form>
      <div className="job-list">{services.length ? services.map(service => <article className="job" key={service.id}><div className="job-icon">◇</div><div className="job-main"><strong>{service.title}</strong><p>{service.briefing || "Sem briefing informado."}</p></div><span className="job-status">{service.status}</span>{service.estimated_value != null && <small>R$ {Number(service.estimated_value).toFixed(2)}</small>}</article>) : <Empty text="Nenhum serviço cadastrado." />}</div>
    </section>
    <section className="panel" style={{ marginTop: 20 }}>
      <span className="kicker">AGENTE DE CAPAS</span><h3>Gerar e validar capa do e-book</h3>
      <p>A geração por IA depende do orçamento aprovado. Com orçamento zero, esta ação fica bloqueada. Uma capa existente pode ser conferida no Studio.</p>
      <label>Selecionar e-book<select value={coverProduct?.id || coverProductId} onChange={e => setCoverProductId(e.target.value)}><option value="">Escolha um e-book com conteúdo</option>{products.filter(p => p.metadata?.content_data).map(p => <option key={p.id} value={p.id}>{p.title || p.topic}{p.metadata?.artifact_paths?.cover?.path ? " · já tem capa" : " · sem capa"}</option>)}</select></label>
      <div className="form-footer"><span>{coverProduct ? (hasCoverPath ? "Capa registrada" : "Capa pendente") : "Nenhum e-book com conteúdo disponível"}</span><Button primary onClick={generateCover} disabled={!coverProduct || !aiAllowed}>{hasCoverPath ? "Regenerar capa" : "Gerar capa"} ↗</Button><Button onClick={rebuild} disabled={!coverProduct || !aiAllowed || (coverProduct?.metadata?.content_data?.illustrations || []).length < 8}>Reconstruir PDF/DOCX</Button></div>
      {coverUrl && <img src={coverUrl} alt={"Capa de " + (coverProduct?.title || coverProduct?.topic)} style={{ display: "block", width: "min(220px, 100%)", marginTop: 16, borderRadius: 8 }} />}
    </section>
  </Page>;
}
function ProductCard({ p, onClick }) { const cover = p.metadata?.artifacts?.cover || p.metadata?.cover_url; return <article className="product-card detailed" onClick={onClick}><div className="cover-placeholder" style={{ position: "relative", overflow: "hidden", padding: 0 }}>{cover ? <img src={cover} alt={`Capa de ${p.title || p.topic}`} loading="lazy" style={{ width: "100%", height: "100%", objectFit: "cover", borderRadius: "6px" }} /> : <span style={{ padding: 10 }}>H</span>}<small style={{ position: "absolute", bottom: 8, left: 8, padding: "3px 5px", borderRadius: 4, background: "rgba(8,12,24,.82)" }}>{p.status}</small></div><div className="product-info"><span className="tag">EBOOK</span><h4>{p.title || p.topic}</h4><p>{p.topic}</p><div className="product-meta"><span>stage: {p.current_stage}</span><span>{p.metadata?.quality_score ? `${p.metadata.quality_score}/100` : "quality —"}</span></div></div></article>; }
function Products({ items, select }) { return <Page title="Produtos" sub="Catálogo persistido no Supabase."><div className="product-grid">{items.length ? items.map(p => <ProductCard key={p.id} p={p} onClick={() => select(p)} />) : <Empty text="Nenhum produto ainda." />}</div></Page>; }
function Jobs({ jobs, products, action }) { const productFor = j => products.find(p => p.metadata?.job_id === j.id); return <Page title="Jobs" sub="Fila real com estado e controles operacionais."><div className="job-list">{jobs.length ? jobs.map(j => { const p = productFor(j); const active = ["pending", "running", "retrying"].includes(j.status); return <article className="job" key={j.id}><div className={`job-icon ${j.status}`}>↻</div><div className="job-main"><strong>{p?.title || p?.topic || j.job_type}</strong><p>{j.error_message || `${j.job_type} • ${j.id}`}</p></div><span className={`job-status ${j.status}`}>{j.status}</span><small>{j.attempts}/{j.max_attempts}</small>{active && p && <div className="job-actions"><Button onClick={() => action(() => call(`/api/v1/products/${p.id}/pause`, { method: "POST" }), "Produção pausada.")}>Pausar</Button><Button onClick={() => action(() => call(`/api/v1/jobs/${j.id}/cancel`, { method: "POST" }), "Job cancelado.")}>Cancelar</Button></div>}{j.status === "paused" && p && <div className="job-actions"><Button primary onClick={() => action(() => call(`/api/v1/products/${p.id}/resume`, { method: "POST" }), "Produção retomada.")}>Retomar</Button></div>}</article>; }) : <Empty text="Nenhum job persistido." />}</div></Page>; }
function Studio({ product, notify, refresh }) {
  const [title, setTitle] = useState(product?.title || "");
  useEffect(() => setTitle(product?.title || ""), [product?.id, product?.title]);
  if (!product) return <Page title="Studio" sub="Selecione um produto no catálogo." />;
  const save = async () => {
    try {
      await call("/api/v1/products/" + product.id, { method: "PATCH", body: JSON.stringify({ title }) });
      notify("Produto atualizado.");
      await refresh();
    } catch (e) { notify(e.message); }
  };
  const storedArtifacts = product.metadata?.artifacts || {};
  const artifactEntries = Object.entries(storedArtifacts).length
    ? Object.entries(storedArtifacts)
    : [
        ["PDF", product.metadata?.pdf_url],
        ["DOCX", product.metadata?.document_url || product.metadata?.docx_url],
        ["Capa", product.metadata?.cover_url],
      ].filter(([, url]) => Boolean(url));
  return <Page title="Studio" sub="Edite o produto e abra os arquivos realmente salvos no armazenamento.">
    <div className="panel">
      <label>Título<input value={title} onChange={e => setTitle(e.target.value)} /></label>
      <p>Status: <b>{product.status}</b> · etapa: <b>{product.current_stage}</b></p>
      <Button primary onClick={save}>Salvar alterações</Button>
    </div>
    <div className="panel">
      <h3>Arquivos do produto</h3>
      {artifactEntries.map(([key, value]) => <p key={key}><b>{key}:</b> <a href={value} target="_blank" rel="noreferrer">abrir arquivo ↗</a></p>)}
      {!artifactEntries.length && <p>Os arquivos aparecerão quando o worker concluir a geração.</p>}
    </div>
  </Page>;
}
function RadarView({ data, run }) { return <Page title="Radar" sub="Análise de oportunidade sem promessa de resultado."><Button primary onClick={run}>Analisar oportunidade</Button>{data && <div className="two-col"><div className="panel"><h3>Score {data.score}/100</h3><p>Confiança {data.confidence}%</p>{Object.entries(data.dimensions || {}).map(([k, v]) => <div className="health" key={k}><span>{k}</span><strong>{v}</strong></div>)}</div><div className="panel"><h3>Findings</h3>{(data.findings || []).map(x => <p key={x}>• {x}</p>)}</div></div>}</Page>; }
function Publish({ product, integrations, refresh, notify }) {
  const getIntegration = name => integrations.find(x => x.name?.toLowerCase().includes(name));
  const kiwify = getIntegration("kiwify");
  const hotmart = getIntegration("hotmart");
  const saved = product?.metadata?.publications?.kiwify || {};
  const isPublishable = ["ready_to_publish", "completed"].includes(product?.status);
  const [productId, setProductId] = useState(saved.product_id || "");
  const [checkoutUrl, setCheckoutUrl] = useState(saved.checkout_url || "");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    const publication = product?.metadata?.publications?.kiwify || {};
    setProductId(publication.product_id || "");
    setCheckoutUrl(publication.checkout_url || "");
  }, [product?.id, product?.metadata?.publications?.kiwify?.product_id, product?.metadata?.publications?.kiwify?.checkout_url]);

  const storedArtifacts = product?.metadata?.artifacts || {};
  const artifactEntries = Object.entries(storedArtifacts).length
    ? Object.entries(storedArtifacts)
    : [
        ["PDF", product?.metadata?.pdf_url],
        ["DOCX", product?.metadata?.document_url || product?.metadata?.docx_url],
        ["Capa", product?.metadata?.cover_url],
      ].filter(([, url]) => Boolean(url));

  const saveCheckout = async event => {
    event.preventDefault();
    if (!product?.id || !checkoutUrl.trim()) return;
    setSaving(true);
    try {
      await call("/api/v1/products/" + product.id + "/publication/kiwify", {
        method: "POST",
        body: JSON.stringify({
          product_id: productId.trim() || null,
          checkout_url: checkoutUrl.trim()
        })
      });
      notify?.("Checkout Kiwify salvo no produto. A URL ainda não foi validada por uma compra real.");
      await refresh?.();
    } catch (error) {
      notify?.(error.message);
    } finally {
      setSaving(false);
    }
  };

  if (!product) return <Page title="Publicação" sub="Selecione um ebook pronto para publicação no catálogo." />;

  return <Page title="Publicação" sub="Associe o checkout real da Kiwify ao ebook pronto.">
    <div className="panel">
      <h3>{product.title || product.topic}</h3>
      <p>Kiwify — webhook: <b>{kiwify?.status === "connected" ? "configurado" : "não configurado"}</b></p>
      <p>Hotmart — webhook: <b>{hotmart?.status || "não verificada"}</b></p>
      <p>Arquivos disponíveis: <b>{artifactEntries.length ? "sim" : "não"}</b></p>
      {artifactEntries.map(([key, value]) => <p key={key}><b>{key}:</b> <a href={value} target="_blank" rel="noreferrer">abrir arquivo ↗</a></p>)}
    </div>
    <form className="factory-form" onSubmit={saveCheckout}>
      <h3>Vincular produto da Kiwify</h3>
      <p>Cadastre primeiro o produto na Kiwify, configure a entrega do PDF e copie o link oficial da aba Links.</p>
      <label>ID do produto (opcional)<input value={productId} onChange={event => setProductId(event.target.value)} placeholder="ID mostrado nos dados do produto" /></label>
      <label>Link de checkout HTTPS<input type="url" required value={checkoutUrl} onChange={event => setCheckoutUrl(event.target.value)} placeholder="https://pay.kiwify.com.br/..." /></label>
      <div className="form-footer">
        <span>Ebook pronto · checkout salvo, ainda não validado por compra</span>
        <Button primary type="submit" disabled={saving || !isPublishable}>{saving ? "Salvando…" : "Salvar checkout"}</Button>
      </div>
      {saved.checkout_url && <p>Checkout registrado: <a href={saved.checkout_url} target="_blank" rel="noreferrer">abrir checkout ↗</a> · <b>não testado</b></p>}
      {!isPublishable && <p>Finalize a geração e a revisão do ebook antes de vincular o checkout.</p>}
    </form>
    <div className="panel">
      <p>O Hermes recebe eventos de venda, reembolso e chargeback da Kiwify. O cadastro, preço e entrega do produto são configurados na conta Kiwify; o Hermes não declara uma venda antes de receber o evento confirmado pela plataforma.</p>
    </div>
  </Page>;
}
function SalesView({ data, load }) {
  const money = value => value == null ? "—" : new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" }).format(Number(value));
  return <Page title="Vendas" sub="Receita calculada a partir de eventos reais da Kiwify e Hotmart.">
    <Button primary onClick={load}>Atualizar vendas</Button>
    {data ? <>
      <div className="metric-grid">
        <Metric label="Faturamento (BRL)" value={money(data.revenue)} />
        <Metric label="Pedidos líquidos" value={data.orders ?? "—"} />
        <Metric label="Ticket médio" value={money(data.ticket)} />
        <Metric label="Status" value={data.status || "—"} />
      </div>
      <div className="panel" style={{ marginTop: 14 }}>
        <p>{data.message || "Sem observações."}</p>
        {data.status === "error" && <p role="alert">A consulta falhou. Os valores não foram substituídos por estimativas.</p>}
      </div>
    </> : <Empty text="Clique em atualizar para consultar as vendas reais." />}
  </Page>;
}
function ServiceOrdersView({ orders, load, transition }) {
  return <Page title="Pedidos" sub="Pedidos de serviços criados somente após pagamento aprovado e assinatura válida da Kiwify.">
    <div className="form-footer"><span>Fluxo: pagamento → briefing → execução → validação → entrega registrada.</span><Button primary onClick={load}>Atualizar pedidos</Button></div>
    {orders.length ? orders.map(order => <ServiceOrderCard key={order.id} order={order} transition={transition} />) : <Empty text="Nenhum pedido de serviço pago foi registrado. Atualize para consultar o banco." />}
  </Page>;
}
function ServiceOrderCard({ order, transition }) {
  const [briefing, setBriefing] = useState(order.briefing || "");
  const [executionNotes, setExecutionNotes] = useState(order.execution_notes || "");
  const [deliverableUrl, setDeliverableUrl] = useState(order.deliverable?.url || "");
  const [validationPassed, setValidationPassed] = useState(false);
  const [deliveryReference, setDeliveryReference] = useState("");
  const title = order.hermes_services?.title || "Serviço";
  const money = order.amount == null ? "—" : new Intl.NumberFormat("pt-BR", { style: "currency", currency: order.currency || "BRL" }).format(Number(order.amount));
  return <article className="panel" style={{ marginTop: 14 }}>
    <div className="list-row"><div><strong>{title}</strong><small>Pedido {order.external_order_id} · {money}</small></div><span className="status-pill">{order.status}</span></div>
    <p><small>Pagamento confirmado via {order.provider} · {new Date(order.created_at).toLocaleString("pt-BR")}</small></p>
    {order.customer_email && <p><small>Contato do comprador: {order.customer_email}</small></p>}
    {order.status === "awaiting_brief" && <div className="factory-form"><label>Briefing recebido do cliente<textarea value={briefing} onChange={e => setBriefing(e.target.value)} placeholder="Descreva o objetivo, os arquivos recebidos e os requisitos combinados." /></label><Button primary disabled={briefing.trim().length < 20} onClick={() => transition(order.id, { status: "ready_for_execution", briefing })}>Validar briefing</Button></div>}
    {order.status === "ready_for_execution" && <Button primary onClick={() => transition(order.id, { status: "in_progress" })}>Iniciar execução</Button>}
    {order.status === "in_progress" && <div className="factory-form"><label>Registro da execução<textarea value={executionNotes} onChange={e => setExecutionNotes(e.target.value)} placeholder="Registre o que foi feito e quais verificações foram executadas." /></label><Button primary disabled={executionNotes.trim().length < 20} onClick={() => transition(order.id, { status: "validation_required", execution_notes: executionNotes })}>Enviar para validação</Button></div>}
    {order.status === "validation_required" && <div className="factory-form"><label>Link do arquivo/entrega<input value={deliverableUrl} onChange={e => setDeliverableUrl(e.target.value)} placeholder="https://..." /></label><label><input type="checkbox" checked={validationPassed} onChange={e => setValidationPassed(e.target.checked)} /> Confirmei que revisei e validei o arquivo</label><Button primary disabled={!validationPassed || !/^https?:\/\//i.test(deliverableUrl)} onClick={() => transition(order.id, { status: "completed", validation_passed: true, deliverable: { url: deliverableUrl } })}>Aprovar entrega</Button></div>}
    {order.status === "completed" && <div className="factory-form"><p>Entrega validada. Envie o arquivo ao cliente pelo canal contratado e registre a confirmação abaixo.</p><label>Referência de entrega<input value={deliveryReference} onChange={e => setDeliveryReference(e.target.value)} placeholder="Link enviado, protocolo ou comprovante" /></label><Button primary disabled={deliveryReference.trim().length < 4} onClick={() => transition(order.id, { status: "delivered", delivery_reference: deliveryReference })}>Registrar entrega realizada</Button></div>}
    {order.status === "payment_reversed" && <p role="alert">Pagamento estornado ou contestado. Execução e entrega bloqueadas.</p>}
    {order.deliverable?.url && <p><a href={order.deliverable.url} target="_blank" rel="noreferrer">Abrir arquivo validado ↗</a></p>}
  </article>;
}
function AnalyticsView({ data, load }) { return <Page title="Analytics" sub="Insights calculados a partir dos dados persistidos."><Button primary onClick={load}>Atualizar analytics</Button>{data ? <div className="two-col"><div className="panel"><pre>{JSON.stringify(data, null, 2)}</pre></div></div> : <Empty text="Nenhuma leitura carregada." />}</Page>; }
function ChatView({ chat, input, setInput, send }) { return <Page title="Hermes" sub="Assistente operacional conectado ao AI Gateway."><div className="panel chat-panel"><div className="chat-history">{chat.length ? chat.map((m, i) => <div className={`bubble ${m.role}`} key={i}><span>{m.role === "user" ? "Você" : "Hermes"}</span><p>{m.text}</p>{m.meta && <small>{m.meta}</small>}</div>) : <p>Envie uma instrução. Se o Gemini estiver indisponível, o erro será mostrado claramente.</p>}</div><form className="chat-form" onSubmit={send}><input value={input} onChange={e => setInput(e.target.value)} placeholder="Fale com Hermes…"/><Button primary type="submit">Enviar ↗</Button></form></div></Page>; }
function DiagnosticsPanel({ data }) { if (!data) return <Empty text="Diagnóstico ainda não executado." />; return <div className="panel diagnostics-grid">{data.checks.map((x, i) => <div className="diag-row" key={`${x.name}-${i}`}><i className={x.status === "online" || x.status === "ready" ? "online" : "offline"}></i><strong>{x.name}</strong><span>{x.status}</span><small>{x.message || ""}</small></div>)}</div>; }
function Integrations({ items, diagnostics, runDiagnostics }) {
  const [kiwify, setKiwify] = useState(null);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const testKiwify = async () => {
    setBusy("test");
    setMessage("");
    try {
      const result = await call("/api/v1/kiwify/status");
      setKiwify(result);
      setMessage(result.message || (result.connected ? "Kiwify autenticada." : "Credenciais detectadas; conexão ainda não confirmada."));
    } catch (error) {
      setMessage(error.message);
      setKiwify({ connected: false });
    } finally { setBusy(""); }
  };
  const setupKiwifyWebhook = async () => {
    setBusy("webhook");
    setMessage("");
    try {
      const result = await call("/api/v1/kiwify/webhook/setup", { method: "POST" });
      setMessage(result.message || "Webhook configurado.");
      await testKiwify();
    } catch (error) {
      setMessage(error.message);
    } finally { setBusy(""); }
  };
  return <Page title="Integrações" sub="Teste as conexões reais e configure o recebimento de vendas.">
    <div className="panel">
      <div className="section-heading"><div><K>KIWIFY</K><h3>Conexão comercial</h3></div><strong>{kiwify?.connected ? "Conectada" : kiwify?.configured ? "Credenciais detectadas" : "Aguardando teste"}</strong></div>
      <p>{kiwify?.message || "Teste o OAuth para confirmar que o Hermes consegue consultar o catálogo da sua conta."}</p>
      {kiwify?.connected && <p>Produtos retornados pela API: <b>{kiwify.product_count ?? "consulta concluída"}</b></p>}
      <div className="form-footer">
        <Button primary onClick={testKiwify} disabled={Boolean(busy)}>{busy === "test" ? "Testando…" : "Testar OAuth Kiwify"}</Button>
        <Button onClick={setupKiwifyWebhook} disabled={Boolean(busy) || !kiwify?.connected}>{busy === "webhook" ? "Configurando…" : "Configurar webhook"}</Button>
        <a href="https://dashboard.kiwify.com.br" target="_blank" rel="noreferrer">Abrir painel Kiwify ↗</a>
      </div>
      {message && <p role="status">{message}</p>}
      <small>O webhook é criado uma única vez para evitar duplicatas. A criação do produto, upload do PDF/capa e geração do checkout continuam no painel da Kiwify.</small>
    </div>
    <Button onClick={runDiagnostics}>Testar todas as conexões</Button>
    <DiagnosticsPanel data={diagnostics} />
    <div className="integration-list">{items.length ? items.map(x => <div className="panel" key={x.name}><strong>{x.name}</strong><p>{x.status}</p><small>{x.message}</small></div>) : <Empty text="Nenhuma integração retornada pelo backend." />}</div>
  </Page>;
}
function Experiments({ products, radar }) { return <Page title="Experimentos" sub="Área para comparar temas e resultados reais."><div className="metric-grid"><Metric label="Produtos" value={products.length}/><Metric label="Radar disponível" value={radar ? "sim" : "não"}/></div><Empty text="Os experimentos usam somente produtos e análises persistidos; não há conversões inventadas." /></Page>; }
function Agents() {
  const [status, setStatus] = useState(null);
  const [runs, setRuns] = useState([]);
  const [prompt, setPrompt] = useState("");
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState("");
  const [loadError, setLoadError] = useState("");

  const load = async () => {
    try {
      const [s, r] = await Promise.all([call("/api/v1/agents/status"), call("/api/v1/agents/runs")]);
      setStatus(s);
      setRuns(Array.isArray(r?.runs) ? r.runs : []);
      setLoadError("");
    } catch (error) {
      setLoadError(error.message || "Não foi possível carregar o estado dos agentes.");
    }
  };

  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, []);

  const dispatch = async (e) => {
    e.preventDefault();
    if (!prompt.trim() || !status?.dispatch_ready || sending) return;
    setSending(true);
    setMessage("");
    try {
      const result = await call("/api/v1/agents/dispatch", { method: "POST", body: JSON.stringify({ agent: "Hermes Chefe", input: { prompt } }) });
      setPrompt("");
      setMessage(result?.status === "queued"
        ? "Missão registrada na fila. A execução ainda precisa ser confirmada pelo worker."
        : "O backend não confirmou o enfileiramento da missão.");
      await load();
    } catch (error) {
      setMessage(error.message || "A missão não foi enviada.");
    } finally {
      setSending(false);
    }
  };

  const dispatchReady = status?.dispatch_ready === true;
  const budget = status?.ai_budget;
  return <Page title="Agentes" sub="Estado real do orquestrador, dependências e execuções persistidas.">
    {loadError && <div className="notice" role="alert">Falha ao consultar agentes: {loadError}</div>}
    <div className="metric-grid">
      <Metric label="Hermes Chefe" value={status?.chief || "carregando"} />
      <Metric label="Despacho" value={dispatchReady ? "LIBERADO" : "BLOQUEADO"} />
      <Metric label="Execuções registradas" value={runs.length} />
      <Metric label="Fila registrada" value={runs.filter(r => ["pending","running","retrying","queued"].includes(r.status || r.job_status)).length} />
    </div>
    {!dispatchReady && status && <div className="notice" role="status">
      Execução por IA desativada. Motivo: {budget?.reason || status.chief || "dependências não confirmadas"}. O orçamento permanece protegido; esta tela não enviará tarefas enquanto o backend não liberar o despacho.
    </div>}
    <div className="panel">
      <div className="section-heading"><div><K>EQUIPE</K><h3>Agentes especialistas</h3></div></div>
      <div className="product-row">{(status?.agents || []).map(a => <article className="metric" key={a.name}><span>{a.role}</span><strong>{a.name}</strong><small>{a.status}</small></article>)}</div>
    </div>
    <form className="factory-form" onSubmit={dispatch}>
      <label>Nova missão do Hermes Chefe<textarea value={prompt} onChange={e => setPrompt(e.target.value)} placeholder="Ex.: analisar os jobs com falha e apontar a causa provável." /></label>
      <div className="form-footer"><span>O envio só é liberado após orçamento, fila e worker serem confirmados.</span><Button primary type="submit" disabled={!dispatchReady || sending || prompt.trim().length < 8}>{sending ? "Enviando…" : "Enviar missão ↗"}</Button></div>
      {message && <p role="status">{message}</p>}
    </form>
    <div className="panel"><div className="section-heading"><div><K>HISTÓRICO</K><h3>Execuções persistidas</h3></div></div>
      {runs.length ? runs.slice(0,10).map(r => <article className="panel" key={r.id}><div className="list-row"><strong>{r.job_status || r.status}</strong><span>{r.instruction || r.input?.prompt || "Tarefa sem resumo"}</span><small>{r.agent || "Hermes Chefe"} · {r.attempts ?? 0}/{r.max_attempts ?? 3}</small></div>{r.output?.output && <details><summary>Ver síntese do Chefe</summary><p>{r.output.output}</p><details><summary>Análises dos especialistas</summary>{Object.entries(r.output.specialists || {}).map(([name, finding]) => <p key={name}><b>{name}:</b> {finding}</p>)}</details></details>}{r.job_error && <p role="alert">{r.job_error}</p>}</article>) : <Empty text={loadError ? "Histórico indisponível até restabelecer a API." : "Nenhuma execução de agente registrada."} />}
    </div>
  </Page>;
}
function Automation({ jobs }) { const active = useMemo(() => jobs.filter(j => ["pending", "running", "retrying"].includes(j.status)).length, [jobs]); return <Page title="Automação" sub="Visão operacional da fila e do worker."><div className="metric-grid"><Metric label="Jobs ativos" value={active}/><Metric label="Jobs totais" value={jobs.length}/></div><Empty text="A execução automática ocorre no worker; este painel não finge agendamentos que ainda não existem no backend." /></Page>; }
function Logs({ jobs }) { return <Page title="Logs" sub="Eventos de jobs retornados pelo backend."><div className="job-list">{jobs.map(j => <div className="panel" key={j.id}><strong>{j.status}</strong><p>{j.id}</p><small>{j.error_message || "sem erro"}</small></div>)}</div></Page>; }
function WETGuide() {
  const [youtubeStatus, setYoutubeStatus] = useState({ loading: true, connected: false });
  useEffect(() => {
    let active = true;
    call("/api/youtube/connection/status")
      .then(data => { if (active) setYoutubeStatus({ loading: false, ...data }); })
      .catch(error => { if (active) setYoutubeStatus({ loading: false, connected: false, error: error.message }); });
    return () => { active = false; };
  }, []);
  const cards = [
    ["01 · Direção WET", "Hermes Chefe coordena prioridades, delega tarefas, exige evidências e mantém o orçamento bloqueado por padrão."],
    ["02 · Pesquisa comercial", "Radar compara demanda, concorrência, intenção de compra, monetização, dificuldade de produção, sazonalidade e risco de direitos. Nenhum nicho é escolhido só por volume de buscas."],
    ["03 · Produção audiovisual", "Roteiro → pesquisa de fontes → storyboard → assets licenciados → narração → FFmpeg → legendas → thumbnail → auditoria técnica e editorial."],
    ["04 · Publicação YouTube", "OAuth no backend, tokens protegidos, upload inicialmente privado, idempotência, retomada de upload e aprovação antes de publicar publicamente."],
    ["05 · Aprendizado", "Analytics mede impressões, CTR, retenção, tempo de exibição, inscritos e receita disponível. O Chefe transforma evidências em hipóteses e novos testes."],
    ["06 · Evolução semanal", "Auditoria isolada roda semanalmente, executa testes e verificações estáticas, registra riscos, regressões e propostas num relatório. Não altera nem publica código sozinha."]
  ];
  const requirements = [
    ["YouTube Data API v3", "Obrigatória", "Upload, metadados, status e thumbnails; quota diária do Google."],
    ["YouTube Analytics API", "Obrigatória para aprender", "Métricas do canal e desempenho dos vídeos."],
    ["Google OAuth 2.0", "Obrigatória", "Consentimento do proprietário do canal; tokens ficam somente no servidor."],
    ["Supabase", "Já existe; ampliar", "Persistência de nichos, roteiros, vídeos, artefatos, aprovações, métricas e memória operacional."],
    ["Worker + FFmpeg", "Obrigatório", "Renderização e tarefas pesadas; hospedagem atual precisa ser validada para memória, CPU e duração."],
    ["Motor de IA", "Escolher por custo e qualidade", "Adaptador de provedores. Gemini pode ser testado no free tier se elegível e dentro da quota; sem fallback pago automático."]
  ];
  return <Page title="WET · Guia Mestre de Operação" sub="Documento principal de trabalho: arquitetura, dependências, critérios de conclusão e evolução controlada do Hermes.">
    <div className="hero"><div><K>WET / OPERATING BLUEPRINT</K><h2>Uma operação. Uma fonte de verdade.</h2><p>O Chefe coordena; especialistas executam; o Auditor valida; o sistema registra evidências. Nenhum recurso é marcado como concluído sem teste real.</p><span className="job-status">MODO FREE-ONLY · GASTOS BLOQUEADOS</span></div><div className="hero-orbit"><div className="orbit-center">WET<span>OPS</span></div><div className="orbit-dot dot-one">✦</div><div className="orbit-dot dot-two">↗</div><div className="orbit-dot dot-three">◎</div></div></div>
    <div className="panel">
      <div className="panel-title"><strong>Conexão do canal YouTube</strong><span className="job-status">{youtubeStatus.loading ? "VERIFICANDO" : youtubeStatus.connected ? "CONECTADO" : "NÃO CONECTADO"}</span></div>
      <p>As credenciais de integração permanecem somente no servidor. O Hermes consulta a conexão real da conta e não solicita segredos nesta interface.</p>
      {youtubeStatus.connected ? <p>Conta: <b>{youtubeStatus.google_email}</b> · Canal: <b>{youtubeStatus.channel_title || youtubeStatus.channel_id}</b></p> : <p>{youtubeStatus.error ? `Estado da conexão indisponível: ${youtubeStatus.error}` : "Nenhum canal conectado foi confirmado pelo backend."}</p>}
      <a className="primary" href="https://hermes-pro-youtube-api.onrender.com/api/youtube/oauth/start" target="_blank" rel="noreferrer">Conectar canal YouTube com Google ↗</a>
      <p className="panel-note">A autorização não publica vídeos. Os uploads de teste permanecerão privados; nenhuma credencial é solicitada ou exibida nesta página.</p>
    </div>
    <div className="section-heading"><div><K>ARQUITETURA OPERACIONAL</K><h3>Fluxo ponta a ponta</h3></div></div>
    <div className="panel"><div className="pipeline">{["WET / OBJETIVOS", "CHEFE", "RADAR", "ROTEIRO", "DIREÇÃO", "TTS", "FFMPEG", "AUDITOR", "YOUTUBE", "ANALYTICS", "APRENDIZADO"].map((x,i)=><span key={x}>{i ? "→ " : ""}{x}</span>)}</div><p className="panel-note">Cada etapa deve produzir registro persistido, logs, status, custo estimado, artefatos e evidência de validação.</p></div>
    <div className="two-col">{cards.map(([title,body])=><article className="panel" key={title}><span className="kicker">WET STANDARD</span><h3>{title}</h3><p>{body}</p></article>)}</div>
    <div className="section-heading"><div><K>DEPENDÊNCIAS REAIS</K><h3>O que precisa existir</h3></div></div>
    <div className="panel"><div className="job-list">{requirements.map(([name,status,detail])=><article className="job" key={name}><div className="job-main"><strong>{name}</strong><p>{detail}</p></div><span className="job-status">{status}</span></article>)}</div></div>
    <div className="section-heading"><div><K>IA · ESTRATÉGIA</K><h3>Qual inteligência usar</h3></div></div>
    <div className="panel"><h3>Não prender o Hermes a uma única IA</h3><p>O Hermes precisa de uma camada de modelos intercambiáveis: um modelo principal para pesquisa e raciocínio, um modelo econômico para classificação e tarefas simples, e ferramentas determinísticas para renderização, validação e cálculos. A escolha do provedor só será liberada após teste de qualidade, quota gratuita, disponibilidade no Brasil, política de dados e risco de cobrança.</p><p><b>Recomendação inicial:</b> testar Gemini Flash no nível gratuito disponível para a conta, mantendo chamadas externas bloqueadas até validar quota e orçamento. OpenAI API não deve ser presumida gratuita. Não habilitar fallback pago, fine-tuning ou cobrança automática.</p></div>
    <div className="section-heading"><div><K>EVOLUÇÃO CONTROLADA</K><h3>Revisão semanal em sistema separado</h3></div></div>
    <div className="panel"><p>O workflow WET Weekly Evolution deve rodar isolado do servidor do Hermes. Toda semana ele executa testes, análise estática, verifica dependências e configurações, compara falhas e gera um relatório com: o que mudou, o que quebrou, o que falta, riscos, oportunidades e propostas priorizadas.</p><p>O sistema pode aprender com resultados e avaliações salvos, mas não deve reescrever o próprio código, trocar modelos, mexer em segredos ou publicar alterações sem auditoria e aprovação. A evolução autônoma começa propondo mudanças verificáveis; promoção para produção continua protegida.</p><p><b>Entrega semanal:</b> relatório versionado como artefato do GitHub Actions e resumo no próprio run. Não exige uma API de IA paga.</p></div>
    <div className="section-heading"><div><K>CRITÉRIO DE PRONTO</K><h3>O que conta como funcionando</h3></div></div>
    <div className="panel"><ul><li>Gerar um vídeo completo a partir de um job persistido no Hermes.</li><li>Renderizar MP4 com FFmpeg no worker de produção.</li><li>Passar auditoria de áudio, vídeo, duração, legibilidade, direitos e conteúdo.</li><li>Autorizar YouTube via OAuth e enviar um vídeo privado de teste.</li><li>Consultar Analytics e salvar métricas com data de coleta.</li><li>Reexecutar jobs com segurança, sem duplicar uploads nem consumir orçamento não aprovado.</li><li>Exibir status e evidências reais nesta interface.</li></ul></div>
  </Page>;
}

createRoot(document.getElementById("root")).render(<App />);
