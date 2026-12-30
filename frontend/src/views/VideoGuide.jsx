import "./video-factory.css";

const stages = [
  ["01", "Tema e roteiro", "O Hermes usa o tema informado e gera um roteiro original em português brasileiro, dividido em cenas com título, descrição e tags."],
  ["02", "Auditoria editorial", "Verifica quantidade de cenas, extensão, promessas enganosas e estrutura. Conteúdo evergreen não recebe estatísticas ou fontes inventadas."],
  ["03", "Narração brasileira", "gTTS gera narração em português sem carregar modelos pesados no worker. Depende de conexão externa e pode sofrer limites temporários."],
  ["04", "Edição e legendas", "FFmpeg monta vídeo MP4 em 16:9 ou 9:16, com artes tipográficas originais, narração, legendas visuais e arquivo SRT."],
  ["05", "Thumbnail e controle", "Gera thumbnail original, valida duração e tamanho do MP4 e registra o resultado da auditoria."],
  ["06", "YouTube privado", "Com OAuth ativo, envia o vídeo com privacyStatus=private, aplica thumbnail e acompanha o processamento."],
  ["07", "Publicação pública", "O vídeo continua privado até uma ação explícita de aprovação na página Fábrica audiovisual."],
];

export default function VideoGuide() {
  return (
    <main className="video-factory">
      <header className="video-hero">
        <div>
          <span className="video-eyebrow">WET / VIDEO OPERATING GUIDE</span>
          <h1>Guia de produção audiovisual</h1>
          <p>Fluxo técnico e critérios de qualidade da fábrica de vídeos do Hermes Pro.</p>
        </div>
      </header>

      <section className="video-list">
        <div className="video-section-heading">
          <span>PIPELINE / 07 ETAPAS</span>
          <h2>Da ideia ao canal</h2>
          <p>O trabalho só avança quando a etapa anterior deixa um resultado verificável.</p>
        </div>
        <div className="video-items">
          {stages.map(([number, title, description]) => (
            <article className="video-card" key={number}>
              <div className="video-card-top">
                <span className="video-status">{number}</span>
                <span className="video-meta">HERMES VIDEO ENGINE</span>
              </div>
              <h3>{title}</h3>
              <p>{description}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="video-layout">
        <article className="video-form">
          <div className="video-section-heading">
            <span>MODELOS E FERRAMENTAS</span>
            <h2>Operação sem serviços pagos</h2>
          </div>
          <p>No modo infantil atual, o roteiro é montado por um template local determinístico, sem consumir cota de IA. Gemini só entra em outros fluxos quando a configuração gratuita está habilitada.</p>
          <p>Importante: esta fábrica não usa um modelo generativo de vídeo como Sora ou Seedance. gTTS gera a narração em português; FFmpeg monta cenas gráficas originais em 360p, com uma thread, legendas e áudio em MP4. O MP4 e a thumbnail ficam codificados nos campos persistentes do registro de vídeo no PostgreSQL, sem depender de bucket externo; cada MP4 tem limite de 8 MB para proteger a cota gratuita. Assim, não há créditos pagos de vídeo, mas o estilo é editorial/tipográfico, não cenas cinematográficas geradas por IA.</p>
          <p>O envio usa a quota diária da YouTube Data API. O Hermes não altera automaticamente vídeos privados para públicos.</p>
        </article>
        <article className="video-form">
          <div className="video-section-heading">
            <span>POLÍTICA DE PUBLICAÇÃO</span>
            <h2>Privado por padrão</h2>
          </div>
          <p>Todo upload é criado como privado. O Hermes verifica se o YouTube concluiu o processamento antes de habilitar a ação de publicação.</p>
          <p>O botão “Aprovar e publicar” executa a mudança para público. Sem essa aprovação, o vídeo permanece privado.</p>
          <p>Os vídeos são produzidos com elementos visuais originais. O roteiro não deve inventar estatísticas, fontes, promessas financeiras ou alegações médicas.</p>
        </article>
      </section>
    </main>
  );
}
