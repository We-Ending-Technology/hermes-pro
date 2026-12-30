import { useCallback, useEffect, useRef, useState } from "react";
import { call } from "../api.js";
import "./video-factory.css";

const STATUS_LABELS = {
  queued: "Na fila",
  researching: "Pesquisando",
  scripting: "Escrevendo roteiro",
  narrating: "Narrando",
  rendering: "Renderizando",
  auditing: "Auditando",
  ready_for_review: "Pronto para revisão",
  uploading_private: "Enviando como privado",
  processing: "Processando no YouTube",
  uploaded_private: "Privado no YouTube",
  approved_publication: "Aprovado",
  publishing: "Publicando",
  published: "Publicado",
  failed: "Falhou",
  paused: "Pausado",
};

function formatDuration(value) {
  const seconds = Math.max(0, Math.round(Number(value) || 0));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (!bytes) return "—";
  return bytes >= 1024 * 1024
    ? (bytes / (1024 * 1024)).toFixed(1) + " MB"
    : Math.ceil(bytes / 1024) + " KB";
}

export default function VideoFactory() {
  const [items, setItems] = useState([]);
  const initialProductionStarted = useRef(false);
  const [topic, setTopic] = useState("");
  const [aspectRatio, setAspectRatio] = useState("16:9");
  const [duration, setDuration] = useState("90");
  const [connected, setConnected] = useState(false);
  const [channel, setChannel] = useState("");
  const [busy, setBusy] = useState(false);
  const [activeAction, setActiveAction] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      let [videos, youtube] = await Promise.all([
        call("/api/v1/videos"),
        call("/api/youtube/connection/status"),
      ]);
      if (youtube?.connected) {
        try {
          const queued = await call("/api/v1/videos/auto-upload-ready", { method: "POST" });
          if (Number(queued?.enqueued) > 0) {
            videos = await call("/api/v1/videos");
          }
        } catch (queueError) {
          console.warn("Auto-upload de vídeos prontos será repetido na próxima atualização.", queueError);
        }
      }

      // Bootstrap the first requested kids video once, using a stable idempotency
      // key so refreshes/retries cannot create duplicate productions.
      if (!initialProductionStarted.current && (!Array.isArray(videos?.items) || videos.items.length === 0)) {
        initialProductionStarted.current = true;
        try {
          await call("/api/v1/videos", {
            method: "POST",
            body: JSON.stringify({
              topic: "Amizade e respeito",
              aspect_ratio: "16:9",
              target_duration_seconds: 60,
              idempotency_key: "hermes-kids-amizade-respeito-bootstrap-v1",
            }),
          });
          videos = await call("/api/v1/videos");
          setNotice("Primeira história infantil registrada automaticamente na fábrica.");
        } catch (bootstrapError) {
          console.error("A produção inicial automática será tentada novamente ao reabrir a fábrica.", bootstrapError);
        }
      }
      setItems(Array.isArray(videos?.items) ? videos.items : []);
      setConnected(Boolean(youtube?.connected));
      setChannel(youtube?.channel_title || youtube?.google_email || "");
      setError("");
    } catch (err) {
      setError(err.message || "Não foi possível carregar a fábrica de vídeos.");
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 20000);
    return () => clearInterval(timer);
  }, [load]);

  const create = async (event) => {
    event.preventDefault();
    if (topic.trim().length < 5 || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const key = globalThis.crypto?.randomUUID?.() || ("video-" + Date.now());
      const result = await call("/api/v1/videos", {
        method: "POST",
        body: JSON.stringify({
          topic: topic.trim(),
          aspect_ratio: aspectRatio,
          target_duration_seconds: Number(duration),
          idempotency_key: key,
        }),
      });
      setTopic("");
      setNotice(result?.reused ? "Vídeo já registrado; recuperei o mesmo trabalho." : "Produção registrada na fila durável.");
      await load();
    } catch (err) {
      setError(err.message || "Não foi possível iniciar a produção.");
    } finally {
      setBusy(false);
    }
  };

  const uploadPrivate = async (videoId) => {
    setActiveAction(videoId);
    setError("");
    setNotice("");
    try {
      await call("/api/v1/videos/" + videoId + "/upload", { method: "POST" });
      setNotice("Envio privado registrado. O worker vai enviar o vídeo ao YouTube.");
      await load();
    } catch (err) {
      setError(err.message || "Não foi possível enfileirar o upload privado.");
    } finally {
      setActiveAction("");
    }
  };

  const publish = async (videoId) => {
    const confirmed = window.confirm(
      "Confirmar publicação PÚBLICA deste vídeo no YouTube? Qualquer pessoa poderá encontrá-lo e assisti-lo."
    );
    if (!confirmed) return;
    setActiveAction(videoId);
    setError("");
    setNotice("");
    try {
      await call("/api/v1/videos/" + videoId + "/publish", { method: "POST" });
      setNotice("O YouTube confirmou a publicação pública.");
      await load();
    } catch (err) {
      setError(err.message || "A publicação pública não foi confirmada.");
    } finally {
      setActiveAction("");
    }
  };

  return (
    <main className="video-factory">
      <header className="video-hero">
        <div>
          <span className="video-eyebrow">WET / MEDIA ENGINE</span>
          <h1>Fábrica de vídeos infantis</h1>
          <p>Histórias educativas originais, artes tipográficas, narração em português, edição e MP4 salvo no PostgreSQL. Os envios ao YouTube são privados; a publicação pública exige sua aprovação.</p>
        </div>
        <div className={"video-connection " + (connected ? "is-connected" : "is-disconnected")}>
          <span className="video-dot" />
          <span>{connected ? "Canal conectado · " + channel : "Canal YouTube não conectado"}</span>
        </div>
      </header>

      {!connected && (
        <section className="video-notice">
          <div>
            <strong>Autorização do YouTube necessária</strong>
            <p>O consentimento anterior chegou ao Hermes, mas a conexão não foi salva enquanto o banco estava indisponível. Reconecte o canal uma vez para liberar os uploads privados.</p>
          </div>
          <a href="https://hermes-pro-youtube-api.onrender.com/api/youtube/oauth/start" target="_blank" rel="noreferrer">
            Conectar YouTube
          </a>
        </section>
      )}

      <section className="video-layout">
        <form className="video-form" onSubmit={create}>
          <div className="video-section-heading">
            <span>01 / PRODUÇÃO</span>
            <h2>Criar história infantil</h2>
            <p>Escolha um tema educativo. O Hermes cria uma história original com Tico, o tatu, sem depender de API de IA paga.</p>
          </div>
          <label className="video-field">
            <span>Tema do vídeo</span>
            <textarea
              value={topic}
              onChange={(event) => setTopic(event.target.value)}
              maxLength={160}
              rows={4}
              placeholder="Ex.: amizade, cores, animais, natureza, números, higiene e respeito"
              required
            />
          </label>
          <div className="video-options">
            <label className="video-field">
              <span>Formato</span>
              <select value={aspectRatio} onChange={(event) => setAspectRatio(event.target.value)}>
                <option value="16:9">YouTube horizontal · 16:9</option>
                <option value="9:16">Shorts vertical · 9:16</option>
              </select>
            </label>
            <label className="video-field">
              <span>Duração aproximada</span>
              <select value={duration} onChange={(event) => setDuration(event.target.value)}>
                <option value="60">1 minuto</option>
                <option value="90">1 min 30 s</option>
                <option value="120">2 minutos</option>
                <option value="180">3 minutos</option>
              </select>
            </label>
          </div>
          <button className="video-primary" type="submit" disabled={busy || topic.trim().length < 5}>
            {busy ? "Registrando produção…" : "Iniciar produção"}
          </button>
          <p className="video-footnote">Roteiro infantil local sem custo de IA · narração gratuita em português · edição FFmpeg · armazenamento privado permanente.</p>
        </form>

        <section className="video-list">
          <div className="video-section-heading video-list-heading">
            <div>
              <span>02 / ESTEIRA</span>
              <h2>Vídeos e publicações</h2>
              <p>MP4s permanentes, prévias reproduzíveis e estado real de cada publicação.</p>
            </div>
            <button type="button" className="video-refresh" onClick={load}>Atualizar</button>
          </div>

          {error && <div className="video-alert" role="alert">{error}</div>}
          {notice && <div className="video-success" role="status">{notice}</div>}

          {items.length === 0 && !error && (
            <div className="video-empty">
              <strong>Nenhum vídeo produzido ainda</strong>
              <span>O primeiro trabalho aparecerá aqui com o roteiro, o MP4 e o estado do upload.</span>
            </div>
          )}

          <div className="video-items">
            {items.map((item) => (
              <article className="video-card" key={item.id}>
                <div className="video-card-top">
                  <span className={"video-status status-" + (item.status || "queued")}>
                    {STATUS_LABELS[item.status] || item.status || "Desconhecido"}
                  </span>
                  <span className="video-meta">{item.aspect_ratio || "16:9"} · {formatDuration(item.duration_seconds)} · {formatBytes(item.video_bytes)}</span>
                </div>
                <h3>{item.title || item.topic}</h3>
                <p>{item.topic}</p>
                {item.error_message && <div className="video-card-error">{item.error_message}</div>}
                {item.preview_url && (
                  <div className="video-preview">
                    <video controls preload="metadata" playsInline src={item.preview_url}>
                      Seu navegador não conseguiu reproduzir este MP4.
                    </video>
                    <span>Prévia do vídeo produzido pelo Hermes</span>
                  </div>
                )}
                <div className="video-card-actions">
                  {item.preview_url && (
                    <a href={item.preview_url} target="_blank" rel="noreferrer">Abrir MP4 em nova aba</a>
                  )}
                  {item.youtube_url && (
                    <a href={item.youtube_url} target="_blank" rel="noreferrer">Abrir no YouTube</a>
                  )}
                  {item.has_captions && (
                    <a href={"/api/hermes?path=" + encodeURIComponent("api/v1/videos/" + item.id + "/captions")}>Baixar SRT</a>
                  )}
                  {item.status === "ready_for_review" && connected && (
                    <button type="button" disabled={activeAction === item.id} onClick={() => uploadPrivate(item.id)}>
                      {activeAction === item.id ? "Enviando…" : "Enviar privado"}
                    </button>
                  )}
                  {item.status === "uploaded_private" && (
                    <button type="button" className="video-publish" disabled={activeAction === item.id} onClick={() => publish(item.id)}>
                      {activeAction === item.id ? "Publicando…" : "Aprovar e publicar"}
                    </button>
                  )}
                  {item.status === "ready_for_review" && !connected && (
                    <a href="https://hermes-pro-youtube-api.onrender.com/api/youtube/oauth/start" target="_blank" rel="noreferrer">
                      Conectar para enviar
                    </a>
                  )}
                </div>
                <small className="video-created">
                  Criado: {item.created_at ? new Date(item.created_at).toLocaleString("pt-BR") : "—"}
                </small>
              </article>
            ))}
          </div>
        </section>
      </section>
    </main>
  );
}
