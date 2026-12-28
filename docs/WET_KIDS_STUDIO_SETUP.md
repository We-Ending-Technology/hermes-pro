# WET Kids Studio — configuração e integrações

## Estado desta entrega

- Interface dedicada criada em `frontend/src/views/KidsStudio.jsx`.
- Navegação do Command Center reduzida a Hermes, Kids Studio, Agentes, Atividades e Integrações.
- Nenhum serviço externo foi contratado, nenhuma credencial foi criada e nenhum vídeo foi publicado.
- A tela distingue itens previstos no repositório de integrações ainda não configuradas.
- O briefing de vídeo é somente uma interface inicial; o pipeline de mídia e os endpoints específicos ainda precisam ser implementados.

## Environment Variables

Configure no serviço correto do Render. Nunca coloque valores em React/Vite, arquivos públicos, GitHub, chat ou logs.

### Já existentes no projeto (confirmar no Render)

- `GEMINI_API_KEY` — geração textual e planejamento; conferir quota e faturamento da conta.
- `GEMINI_MODEL` — modelo textual configurado.
- `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY` — persistência.
- `REDIS_URL` — fila de jobs.
- `CORS_ORIGINS` — origens autorizadas do frontend.

### Necessárias para YouTube

A integração deve usar OAuth 2.0 com consentimento do proprietário do canal. Não usar senha do Google nem expor tokens no frontend.

- `YOUTUBE_CLIENT_ID` — ID OAuth do projeto Google Cloud.
- `YOUTUBE_CLIENT_SECRET` — segredo OAuth, somente no backend/worker.
- `YOUTUBE_REFRESH_TOKEN` — token de renovação, somente no backend/worker, com escopo mínimo necessário.
- `YOUTUBE_CHANNEL_ID` — canal escolhido para publicação.
- `YOUTUBE_UPLOAD_ENABLED=false` — manter desligado até testes e aprovação.
- `YOUTUBE_DEFAULT_MADE_FOR_KIDS=true` — valor padrão para o canal infantil; confirmar classificação correta por vídeo.

Ativar YouTube Data API v3 e YouTube Analytics API no mesmo projeto Google Cloud. Conferir quota, consent screen, escopos e exigências de auditoria/verificação do YouTube antes de produção. Uploads via API de projetos não verificados podem ficar restritos a modo privado até auditoria.

### Renderização e mídia (decidir após prova de conceito)

- `FFMPEG_BIN` — caminho do FFmpeg se não estiver no PATH do worker.
- `MEDIA_STORAGE_BUCKET` — bucket privado para vídeos, áudio, imagens e thumbnails.
- Credenciais do storage — somente no worker/backend; escolher Supabase Storage ou outro storage compatível após avaliar limites gratuitos e tamanho de arquivos.
- `VIDEO_RENDER_ENABLED=false` — não iniciar renderização em lote até validar consumo de CPU, memória e espaço.

### Geração de áudio/vídeo

Ainda falta escolher e integrar um fornecedor de geração de imagem/vídeo/voz. Gemini configurado no projeto não comprova que exista acesso a geração de vídeo, voz ou música. Antes de habilitar:
1. comparar licença comercial, direitos de uso e política de conteúdo infantil;
2. confirmar preço, limites e método de cobrança;
3. preferir fluxo local/FFmpeg e assets originais quando a qualidade for suficiente;
4. só ativar serviços pagos após autorização expressa.

## Pipeline que precisa ser implementado no backend

1. pauta e roteiro original;
2. validação de faixa etária, fatos, direitos e segurança;
3. bíblia de personagens e geração de cenas;
4. narração e música original/licenciada;
5. montagem via FFmpeg;
6. QA técnico (áudio, resolução, duração, legendas, thumbnail);
7. revisão humana no início;
8. upload privado/não listado para teste;
9. aprovação explícita e publicação/agendamento;
10. coleta de Analytics e relatório de receita efetivamente reportada.

Cada etapa deve gerar job persistente, artefatos, logs, tentativas limitadas e estado verificável. Implementar idempotência para impedir uploads duplicados. Nunca publicar automaticamente conteúdo que falhe no QA.

## Proteção e custo

- Não criar ou pedir uma chave privada na interface do site.
- Segredos ficam apenas em Environment Variables do backend/worker.
- Não colocar segredo em `VITE_*`, pois essas variáveis são incorporadas ao bundle público.
- Manter upload, renderização em lote e APIs pagas desativados até aprovação.
- Definir orçamento máximo, limite diário de jobs e botão de pausa global antes de qualquer autonomia.
- Não apagar tabelas, filas ou serviços antigos durante esta migração.

## Critérios de pronto para o primeiro vídeo

- OAuth Google validado e canal confirmado.
- Quota de YouTube verificada.
- Worker com FFmpeg e storage privado testados.
- Um vídeo de teste original gerado e auditado.
- Upload de teste privado concluído sem duplicação.
- Aprovação do proprietário antes de tornar público.
