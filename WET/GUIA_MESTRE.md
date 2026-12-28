# WET — Guia Mestre de Trabalho do Hermes

Este documento é a fonte principal de direção e arquitetura para o projeto. A interface apresenta o resumo operacional; este arquivo mantém o plano técnico versionado.

## Objetivo de negócio
Construir uma fábrica de conteúdo audiovisual com operação enxuta, custo zero até existir receita, seleção de nichos baseada em evidências e ciclo contínuo de melhoria. Receita não é garantida; validar monetização antes de escalar.

## Regras invioláveis
- Free-only: nenhuma API paga, upgrade, billing, worker pago ou serviço com cobrança automática sem autorização expressa.
- Orçamento de IA zero significa chamadas externas bloqueadas. Não contornar o guard nem habilitar fallback pago.
- Nenhuma chave privada, token ou segredo no frontend, logs, commits ou conversa. Segredos só no servidor e em armazenamento protegido.
- Não publicar publicamente sem aprovação explícita inicial. Primeiro upload privado.
- Nenhuma autoalteração de código em produção. Evolução semanal propõe mudanças; testes, auditoria e aprovação precedem merge/deploy.
- Estados de UI devem refletir backend e evidências, nunca simular sucesso.

## Arquitetura-alvo
1. Frontend Hermes/WET: Command Center, WET Guia Mestre, pipeline de vídeo, status de dependências, evidências e relatórios semanais.
2. API FastAPI: autenticação/proxy seguro, catálogo de nichos, jobs, aprovação, OAuth e APIs de vídeo.
3. Supabase/Postgres: nichos, critérios e fontes, roteiros, cenas, assets, vídeos, jobs, tentativas, auditorias, aprovações, conexões OAuth, métricas e memória operacional.
4. Worker isolado: pesquisa/coleta permitida, roteiro, storyboard, TTS, FFmpeg, legendas, thumbnails, auditoria, upload e coleta de métricas.
5. Storage: bucket privado para assets e vídeos em processamento; publicar somente artefatos autorizados.
6. Agentes: Chefe (orquestração), Radar (oportunidades), Pesquisador (fontes/fatos), Roteirista, Diretor, Narrador, Editor, Auditor, Publicador, Analista e Sentinel.
7. WET Weekly Evolution: GitHub Actions separado da API; roda verificações e gera relatório semanal. Não modifica produção.

## Pipeline de nichos
Radar pesquisa e pontua: demanda (busca, tendências e audiência), intenção comercial, concorrência (volume e qualidade dos canais), monetização (anúncios, afiliados, patrocínio e produtos), diferenciação, sazonalidade, risco de direitos, custo/tempo de produção e aderência a formatos. Toda pontuação deve incluir fontes, data, confiança e justificativa. Nicho não é escolhido apenas por CPM estimado ou volume bruto.

## Pipeline de vídeo
Missão → pesquisa com fontes → hipótese de audiência → roteiro original → checagem factual → storyboard/cenas → assets próprios/licenciados → TTS → FFmpeg → legendas → thumbnail → auditoria técnica/editorial/direitos → revisão → upload privado → aprovação → publicação → Analytics → aprendizagem.

## APIs e serviços necessários
- Google OAuth 2.0: consentimento do proprietário do canal; callback HTTPS; state/CSRF; refresh token criptografado no servidor.
- YouTube Data API v3: canal, upload resumível, metadados, thumbnails e status. A quota padrão precisa ser monitorada; quotas não significam serviço ilimitado.
- YouTube Analytics API: métricas de desempenho e receita quando a conta/canal forem elegíveis.
- Supabase: banco e Storage; confirmar buckets, políticas RLS e capacidade.
- FFmpeg: binário no worker. Renderização não deve ocorrer em função serverless frontend.
- TTS: selecionar após teste de licença, qualidade em pt-BR, limites e custo. Preferir motor local/open source se a infraestrutura aguentar.
- Pesquisa: começar com fontes públicas e feeds permitidos; Google Trends não possui uma API pública oficial universal gratuita para todos os usos. Evitar scraping que viole termos.
- IA: camada de abstração de modelos. Testar Gemini Flash no free tier disponível para a conta, com quota/rate limits confirmados. Não presumir disponibilidade gratuita permanente. OpenAI API, fine-tuning e fallback comercial podem gerar cobrança; permanecem desligados sem autorização.

## Dados que precisam ser persistidos
- niche_candidates: critérios, pesos, scores, fontes, data, decisão e confiança.
- video_projects: canal, nicho, idioma, formato, status e aprovação.
- video_jobs: etapa, payload, idempotency_key, tentativas, lease, erros e timestamps.
- video_assets: tipo, storage_path, origem/licença, hash e metadados.
- video_audits: checks, resultados, severidade, evidências e versão das regras.
- youtube_connections: channel_id, scopes, token_ciphertext, expiry; nunca token em texto claro.
- youtube_publications: video_id, privacy_status, upload_status, idempotency_key e URL.
- youtube_metrics_daily: data, views, impressions, CTR, watch time, retention, subscribers e revenue quando disponível.
- agent_lessons: hipótese, evidência, resultado, confiança, versão de prompt/modelo e data.
- weekly_evolution_reports: commit, execução, checks, findings, severidade e recomendações.

## Segurança e operação
- OAuth e tokens somente no backend; criptografia com chave mestra armazenada como secret do servidor, nunca no browser.
- Upload resumível, idempotência e reconciliação para evitar duplicidade.
- Retry exponencial limitado; dead-letter e botão de reprocessamento auditável.
- Kill switch e orçamento fail-closed.
- Limites de CPU/RAM/duração; fila com concorrência baixa no plano gratuito.
- Health/readiness separados; alertas de falha sem prometer 24/7 em hosting gratuito.

## Evolução semanal isolada
Workflow agendado e manual executa: testes, compile, inspeção de dependências, detecção de segredos em diff, módulos ausentes, regressões e inventário de TODOs. Produz artefato Markdown e resumo do run. A memória de projeto é versionada como lições/evidências, não como treinamento automático do modelo. Alterações são propostas em branch/PR e só entram após auditoria. Nenhum agente pode alterar segredos, permissões, orçamento, cobrança ou produção por conta própria.

## Sequência de implantação
1. Corrigir CI e selecionar um único branch/projeto Vercel e um único backend Render compatível.
2. Confirmar Supabase correto, migrations, bucket privado, RLS e worker.
3. Implementar schema e APIs de jobs de vídeo.
4. Empacotar FFmpeg e TTS no worker; teste de render dentro do worker.
5. Implementar auditoria e artefatos.
6. Implementar OAuth e validar scopes/callback HTTPS.
7. Upload privado de um vídeo e reconciliação.
8. Analytics e loop de aprendizagem.
9. Teste de lote pequeno; só então agendamento/autonomia.
10. Avaliar monetização e capacidade antes de escalar.

## Bloqueios conhecidos a confirmar
- Serviço Render anteriormente encontrado não corresponde ao repositório principal e não tem worker dedicado; não redirecionar sem confirmar o serviço certo.
- hermes-commerce-v2 é o projeto Supabase com dados existentes mais bem conhecido; confirmar schema, Storage e RLS antes de migrations.
- HERMES_API_KEY legado ainda foi visto nos ambientes de dois projetos Vercel; remover manualmente, preservando HERMES_API_PROXY_SECRET.
- Não há OAuth YouTube configurado nem conexão salva conhecida.
- O orçamento de IA está zerado; manter bloqueado até plano gratuito e quotas serem validados.
- O vídeo demonstrativo já renderizado fora do worker prova que FFmpeg consegue produzir um MP4 neste ambiente, não prova que a fábrica hospedada esteja integrada.

## Definição de pronto
Só marcar cada etapa como concluída quando houver teste executado no ambiente correto, registro persistido, evidência visível no site e ausência de custo não autorizado.
