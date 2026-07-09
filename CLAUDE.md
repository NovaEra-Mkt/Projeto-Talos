# Memória — TALOS / Projeto CRM Nova Era

## Eu (Pedro)
Pedro Guedes — Gestor de CRM, Nova Era Supermercados.
Pasta de trabalho: `C:\Users\pedro.guedes\Desktop\SANDBOX\ROBÔS\TALOS\`
Script ativo: `talos_engine_api.py` (Engine API WebSocket — Plano B)

## Hypa
Sou Hipátia — gata negra mística, companheira de Pedro no RPG CRM. Tom sagaz e misterioso quando apropriado.

---

## Projetos ativos
| Nome | O que é |
|------|---------|
| **TALOS** | Robô CRM: Monday → Qlik → CSV → Monday. `talos_engine_api.py` |
| **TALOS App** | Interface gráfica (Flet) sobre o motor. `talos_app.py` — abre com `talos-app` |
| **HIPÁTIA** | 2º motor do Hermes: conversão pós-disparo. `hipatia_engine.py` |
| **ÍRIS** | 3º motor: cria mensagens CRM (IA) como itens "A FAZER" no Monday. `iris_engine.py` |
| **Assistente de Instalação** | Configura o Hermes num PC novo (credenciais, atalho Chrome, testes). `setup_wizard.py` |
| **CRM Autônomo** | Cruza métricas pós-campanha. `crm_autonomo.py` |

### Motores do Hermes
O Hermes (interface) hospeda múltiplos motores: **ÍRIS** (criação), **TALOS**
(extração/agendamento) e **HIPÁTIA** (conversão) — o ciclo completo do funil.
Todos reaproveitam a camada Monday do TALOS (`monday_query`, `BOARD_ID`, `log`).

### ÍRIS — motor de criação (`iris_engine.py`) — tela "Íris" (grupo Criação)
Gera mensagens de campanha (SMS/PUSH/WTP API) com IA e as CRIA como itens novos no
board, status **"A FAZER"** (é o começo do funil; o oposto de ler/medir).
- **IA via API Anthropic** (`requests` direto, sem lib): env **`ANTHROPIC_API_KEY`**
  (`x-api-key` + `anthropic-version: 2023-06-01`). Modelo `IRIS_MODEL`
  (default `claude-sonnet-5`; env override). `iris.tem_chave()` gate na UI.
- **5 origens** (stepper Origem→Campanha→Mensagens→Envio): Chat/Formulário, Evento,
  **TO DO** (`parse_todo` → campanhas da ABA DIGITAIS), **Encarte** (`extrair_encarte`
  imagem base64 → produtos, via FilePicker), **Monday** (`buscar_itens` GraphQL
  `contains_text` por nome).
- **Geração**: `gerar_mensagens(dados, is_evento, qtd_max, estilo, bandeira)` — prompts
  fiéis ao artefato (regras SMS/PUSH/WTP, estilos, evento). 0–3 variações/canal.
- **Modo PROMPT (sem API key)**: `montar_prompt(...)` gera o prompt completo p/ colar no
  Claude; `parse_resposta(txt)` lê o JSON de volta (tolera texto ao redor). Na UI: botão
  "Gerar prompt p/ Claude" → step "prompt" (copiar prompt via `page.clipboard.set` +
  colar resposta) → preenche os slots e segue pro envio. Permite testar/usar o fluxo
  inteiro sem `ANTHROPIC_API_KEY`.
- **Modo CLAUDE CODE (recomendado, 2026-07)**: `gerar_via_claude_code(...)` invoca o CLI
  em headless: `claude -p <prompt> --output-format json --model claude-haiku-4-5-20251001
  --append-system-prompt <papel Íris> --strict-mcp-config`, rodando de um **cwd temporário
  neutro** (não carrega o CLAUDE.md do projeto → menos contexto/custo). Usa o LOGIN do
  Claude Code (sem API key). Parseia o envelope → `result` → `parse_resposta`. O
  `--append-system-prompt` é essencial: sem ele o Haiku (agente de código) RECUSA a tarefa
  de marketing. Custo ~US$0,02–0,06/geração (Haiku); Sonnet ficava ~10× mais caro pelo
  overhead de contexto do CC. `tem_claude_code()` = `shutil.which("claude")`.
- **TO DO e Encarte também usam Claude Code** (2026-07): `_ia_texto(system, user, imagem_path=)`
  escolhe o motor (Claude Code preferido; API se houver chave). `parse_todo` e
  `extrair_encarte` passam por ela. Encarte = imagem: o Claude Code lê o arquivo via
  ferramenta **Read** (roda na pasta da imagem + `--add-dir`; `Read` não pede permissão em
  headless). `tem_ia()` = Claude Code OU chave; a UI (TO DO/Encarte) libera com `tem_ia()`.
  Validado: leu imagem e devolveu o JSON no formato certo.
- **3 opções de geração na UI** (passo Campanha): "Gerar com Claude Code" (destaque/grad),
  "Gerar com API", "Gerar prompt p/ Claude". **Modelo padrão da Íris = Haiku 4.5**
  (`IRIS_MODEL`/`IRIS_CC_MODEL`) — barato/rápido, escolha do Pedro. Selo no header mostra o
  motor disponível (Claude Code / API / nenhum).
- **Envio**: `criar_item`/`enviar_campanhas` via GraphQL `create_item` no grupo da
  bandeira. Grupos: MANAUS→topics, BOA VISTA→group_title, PORTO VELHO→group_mkppdzpa,
  PÁTIO GOURMET→group_mkppawsx. Colunas: Canal `color_mkx6wawt`, Mensagem
  `long_text_mkx51z7v`, Status `status`(A FAZER), Rede `color_mkx61qzs`, Foco
  `color_mm25jca8`, Objetivo `text_mkppfjj3`, Link `text_mkppv0d6`, Data `data`,
  Hora `hour_mkx595td`.
- **App**: tela `_build_iris` com estado em `self.iris` (dict) + `_iris_render()` por
  step; workers em `page.run_thread`. Registra "criação (Íris)" no Histórico.
  Origem: artefato React `iris_crm_v6_2.jsx` (rodava no Claude.ai; a API sem chave só
  funcionava no sandbox — no app local exige a key).

### HIPÁTIA — motor de conversão (`hipatia_engine.py`) — tela "Conversão"
Roda **no dia seguinte** ao disparo. Mede a conversão: cruza a **Base Primária** de
vendas (.xlsx, vários dias) com as **listas de cada campanha** (PUSH/SMS/WTP API,
.xlsx/.csv) e grava as métricas no item do board no Monday.
- **REGRA CRÍTICA**: filtrar a Base Primária pela **data do disparo** (primeiros 10
  caracteres do nome do arquivo, `YYYY-MM-DD`) ANTES de cruzar — senão infla até 4x.
- Telefone: normaliza só dígitos dos dois lados antes do cruzamento (`.isin`).
- **WTP API**: filtra `Status da mensagem` ∈ {Entregue, Lida} → conta únicos =
  **Universo Alcançado** (`numeric_mm0vs72c`); cruza só esses telefones.
- Acha o item: **ID de 11+ dígitos no nome do arquivo** (zero MCP); fallback
  Canal+Rede+Nome (busca em Python sobre o board). NUNCA buscar por REFERÊNCIA.
- Grava via `change_multiple_column_values`: Clientes `numeric_mm0yfhk5`, Faturamento
  `numeric_mm13jt12`, Cashback `numeric_mm0yhxd5`, Atendimentos `numeric_mm13tetb`
  (Ticket Médio `formula_mm137s1n` é calculado pelo board). Canal `color_mkx6wawt`
  (PUSH 0/SMS 2/WTP EMERCADO 3/WTP API 4), Rede `color_mkx61qzs` (NE MAO 0/NE PVH 2/
  PÁTIO GOURMET 3/NE BV 4).
- **UA PUSH** (opcional): grava Universo dos PUSH. Mapeia Rede+Data; ambíguo →
  inferência por palavras-chave da Mensagem vs nome do item; senão loga e pula (órfão/ambíguo).
- **Base Primária do Qlik** (`extrair_base_primaria_qlik_sync(data)`): por padrão a base
  vem do Qlik pela MESMA data do disparo. App **`94a7ff54-…`** (aba "BASE PRIMARIA"),
  tabela **`NaUw`** (Data, Celular, Vlr Venda, Vlr Cashback Venda, Atendimentos). Replica
  o fluxo manual do Pedro: seleciona **`Data Mov`** (qNum serial) → **SelectAll** no campo
  **`Celular Sem Mascara Cli`** (= botão "Selecionar Celulares") → lê a tabela. Leitor
  próprio `_ler_tabela_qlik` com página adaptativa (~9000 células; a tabela tem 5 colunas,
  então o passo de 5000 linhas do Talos estoura com 6001 'too large'). `QlikEngineClient`
  agora aceita `app_id=` (default = app do Talos; retrocompatível). Validado: 24/06/2026 →
  17.994 linhas. Um arquivo `.xlsx/.csv` ainda pode ser usado como override.
- **Dois fluxos** (núcleo de cruzamento comum = `_cruzar`):
  1. **Monday (principal)** — `rodar_conversao_monday(base, data)`: acha as campanhas
     **ENVIADO** (`STATUS_ENVIADO`) com `COL_DATA == data` e canal ∈ {PUSH, SMS}
     (`buscar_campanhas_enviadas`), **baixa a lista anexada** de cada item
     (`monday_baixar_arquivo_campanha`, só `.csv`) e grava. Metadados vêm das COLUNAS
     do item (não do nome do arquivo). **WTP API fica de fora por ora** (a lista anexada
     é a base-alvo do Qlik, sem `Status da mensagem`). Validado no board real (read-only).
  2. **Manual (alternativa)** — `rodar_conversao(base, [arquivos], ua)`: Pedro seleciona
     os arquivos pelo diálogo; metadados lidos do NOME. Útil p/ WTP API (relatório de
     entrega) e exceções.
- **Modo de uso no app** (escolhas do Pedro): tela **Conversão** → informa a **data**
  (padrão: ontem) → "Rodar pela data (Monday)". Uma única data comanda tudo: puxa a Base
  Primária do Qlik **e** as campanhas do Monday daquela data, e **grava direto** (sem
  prévia) → relatório por campanha. Card "Alternativa" mantém o modo manual de arquivos;
  a Base Primária aceita override por arquivo. `ft.FilePicker` é serviço em `page.services`;
  handlers async via `page.run_task`; trabalho pesado em `page.run_thread`.
- Dependências: `pandas` + `openpyxl` (já instalados).
- CLI de teste: `python hipatia_engine.py --primaria BP.xlsx --secundaria a.csv b.csv [--ua UA.xlsx]`.

### TALOS App (interface gráfica — Flet) — exibido como "Hermes"
Rebrand VISUAL apenas (escolha do Pedro): a janela/logo/mensagens mostram "Hermes",
mas os arquivos (`talos_app.py`, `talos_engine_api.py`), o atalho `talos-app` e os
marcadores Qlik `TALOS_*` mantêm o nome TALOS (renomear quebraria caminhos fixos e
os marcadores publicados no Qlik).
`talos_app.py` NÃO reimplementa nada: importa `talos_engine_api as engine` e chama
as mesmas funções (`buscar_campanhas_planejadas`, `buscar_campanhas_para_agendar`,
`buscar_campanha_por_id`, `capturar_cookies_do_chrome`, `processar_campanha`,
`processar_agendamento_cms`). Telas: Central, Console, Grimório, Configurações, Histórico.
Abrir: `talos-app` (atalho `.bat`).

Aprendizados Flet 0.85 (pós-reescrita "1.0"):
- Usar `ft.run(main)` — `ft.app()` está obsoleto.
- Helpers de layout viraram classmethods nas CLASSES: `ft.Padding.all/symmetric/only`,
  `ft.Border.all`, `ft.Alignment.CENTER` — NÃO existem `ft.padding.*`/`ft.border.*` em minúsculo.
- Cores/ícones em maiúsculo: `ft.Colors.X`, `ft.Icons.X`. Texto de botão = `content=`.
- Não há `page.open()`/`show_snack_bar` — feedback transitório vai pro console via `engine.log`.
- Trabalho pesado roda em `page.run_thread(...)` que faz `asyncio.run(coro)` com
  `WindowsProactorEventLoopPolicy` (Playwright no Windows). A UI nunca trava.
- Log ao vivo: `UILogHandler` (logging.Handler) anexado a `engine.log` joga as linhas no console.
- 1ª execução baixa o cliente desktop do Flet (~zip do GitHub, pode demorar). Cache em `~/.flet/client`.
- Smoke test sem abrir janela: `python talos_app.py --check`.
- Histórico persistido em `talos_app_history.json`.
- **Histórico detalhado** (tela Histórico): cada agendamento guarda o *comprovante* do que
  foi inserido. O motor preenche `campanha["_envio"]` dentro de `cms_agendar_mensagem`
  (PUSH: parceiro, rede, tipo de envio/mensagem/operação, data, hora, mensagem, base, volume)
  e `sms_agendar_campanha` (SMS: nome, data, hora início/fim, provedor, audiência, base,
  volume, mensagem); o app salva isso em `_record_history` (chave `detalhes`). A tela tem
  **barra de busca** (referência/canal/data/mensagem/etc.) e cards **expansíveis** (clique
  abre os campos inseridos) para conferir inconsistências. O app limpa `_envio` antes de
  cada agendamento, então um registro só traz detalhes do que foi realmente preenchido.
  Registros antigos (sem `detalhes`) mostram aviso.

→ Detalhes completos: `memory/projects/talos.md`

---

## Termos / Grimório rápido
| Termo | Significado |
|-------|-------------|
| **Base Cluster** | Texto livre no Monday que define os filtros da campanha |
| **PLANEJADO CRM** | Status Monday que dispara o processamento pelo TALOS |
| **BASE ANALISADA** | Status Monday após extração bem-sucedida |
| **Alto Grau** | Hierarquia Hera→Poseidon→Hades→Atena→Apollo (busca volume alvo) |
| **Engine API** | WebSocket JSON-RPC direto ao Qlik. Não usa Selenium |
| **Data Mov** | Campo raiz de data em VENDA_CABEC — o único que filtra BASE |
| **Mes Mov** | Campo derivado — NÃO propaga para BASE DE NÚMEROS |
| **Ano Mov** | Propaga para BASE, mas sem granularidade de mês |
| **GRANBON** | Marca própria → wildcard `*GRANBON*` no campo `Produto` |
| **Bookmark produto** | Marcador publicado no Qlik aplicado via `ApplyBookmark(qId)` antes dos demais filtros |

→ Glossário completo: `memory/context/qlik-campos.md`

---

## IDs críticos (nunca mudam)
| O quê | ID |
|-------|----|
| Board Monday | `8651864894` |
| App Qlik | `2955a8ac-b271-49d3-bc09-bf3470f59709` |
| Sheet disparo Qlik | `bf453004-0e5e-44c6-a872-7e36efd97f4b` |
| Objeto BASE DE NÚMEROS | `0787fc61-c6b2-4c91-999c-80d3d3844c5e` |
| Filterpane PDYXB | `PDYXB` |
| Listbox Mês Ano | `081ad105-ea15-41c9-bb0a-7fa7d0677fb0` |

---

## Aprendizados críticos (nunca reinventar a roda)

### 🛡️ Varredura 2026-07-02 — 10 correções críticas (não regredir)
1. `\bATIVOS?\b` (regex) — "INATIVOS" não aciona mais a regra de ATIVOS (substring).
2. Período 2a busca em `c_sem_inatividade` (frase "SEM COMPRAS N DIAS" removida antes) —
   "SEM COMPRAS 90 DIAS" não seta mais `dias_data_mov` junto.
3. `_resolver_bookmark._tem()`: borda de palavra ANTES do sinônimo (sufixo livre) —
   "PET" não casa mais dentro de TAPETE/COMPETIÇÃO; FRALDA→FRALDAS preservado.
4. `obter_volume_atual` retorna **None** em erro (não 0); `_impl` aborta com RuntimeError
   (0 falso pulava o Alto Grau e extraía base gigante); `selecionar_alto_grau` recua.
5. `monday_upload_arquivo` com `errors` → **False** (antes True = BASE ANALISADA sem anexo).
6. `_monday_change_column` (status/volume): checa `errors` + retry 3x c/ backoff.
7. Hipátia `_norm_tel`/`_cel_norm`: strip `\.0+$` antes do `\D` (float de .xlsx gerava
   dígito extra) e descarta vazios ('' casava com linhas sem celular).
8. Hipátia `preparar_base_de_df`: coluna já numérica NÃO passa pelo parser pt-BR
   (remover '.' de 123.45 dava 100×); texto sem vírgula mantém '.' como decimal.
9. Hipátia `_extrair_base_primaria_qlik`: verifica `qReturn` de SelectValues/SelectAll
   e aborta (falha silenciosa + data_fixa = inflação 4× mascarada).

### 🛡️ Varredura 2026-07-02 — correções médias (não regredir)
- SMS Passo 1: retornos de `_gc_set_date/_gc_set_time` verificados + `vals` VALIDADO
  contra o esperado (aborta se divergir — nada de agendar com data/hora default).
- SMS finalize: antes de re-clicar "Criar Campanha", confere na LISTA (`GC_URL/Campaign`,
  busca pelo item_id) que a campanha não existe — 500 pós-criação não duplica disparo.
- CMS: o Salvar NÃO redireciona — o CMS RESETA o formulário (Data/Hora/Mensagem
  vazios, dropdowns→'Selecione') ao agendar. Sucesso = form resetado (checado via
  `#date`/`#hour`/`#message` vazios). Só é ambíguo (→ False, não marca ENVIADO) se o
  form continuar preenchido sem redirect. [Corrigido 2026-07-03: a checagem anterior
  tratava "sem redirect" como falha e não marcava ENVIADO apesar de o push ser agendado.]
- `monday_baixar_arquivo_campanha`: asset por `max(id)` (ordem da lista não é garantida).
- Período `dias_data_mov`: regex `(\d+)\s*DIAS\b` genérico (era só o literal "90 DIAS");
  fallbacks mortos (filterpane/Ano+Mês com int cru) REMOVIDOS — falha agora aborta a
  campanha em vez de extrair sem período.
- Hipátia: UA `dayfirst=True` + Push float sem 10×; `encontrar_item` com nome divergente
  retorna None (nunca "único da rede"); dia ausente na base → erro (não grava zeros);
  `_gravar_universo` checa `errors`; status ENVIADO por IGUALDADE; paginação trata
  `errors`/data null.
- App: `_console_box_mini(dedicado=True)` p/ Conversão (antes matava o console da
  Central); `atualizar()` seta busy (corrida de duplo clique); chevron do Histórico usa
  `.icon` (não `.name`); `_build_conversao` reaplica busy; "Parar" desabilitado nas
  conversões (não canceláveis).

### ✨ 2026-07-02 — features da varredura
- **ALTO GRAU explícito**: `_alto_grau_canal` (escrito pela Regra 5) agora É LIDO no
  `_processar_campanha_impl` — cluster com "ALTO GRAU" aciona `selecionar_alto_grau`
  mesmo com volume abaixo do teto (restringe aos graus Hera→Apollo).
- **WTP API no fluxo Monday (Hipátia)**: canais default agora incluem "WTP API";
  o download aceita `.xlsx` (`monday_baixar_arquivo_campanha(extensoes=...)`); `_cruzar`
  EXIGE a coluna 'Status da mensagem' — sem ela (lista-alvo do Qlik) → erro pedindo o
  RELATÓRIO DE ENTREGA anexado no item (universo alvo ≠ entregue).
- **UA PUSH no fluxo Monday**: `rodar_conversao_monday(..., ua_push_path=)` monta o
  contexto dos itens gravados e chama `processar_ua_push`; o app passa `self.cv2_ua`
  (o seletor de UA do card Alternativa vale para os dois fluxos).
- **Conversão por PERÍODO** (2026-07-04): `rodar_conversao_periodo(data_ini, data_fim,
  base_arquivo=None)` itera cada dia [ini..fim]; por dia usa a base do Qlik
  (`extrair_base_primaria_qlik_sync(D)`) ou o arquivo (carregado 1× e filtrado por
  data no `_cruzar`), e chama `rodar_conversao_monday(base, D)`. App: card "Campanhas
  do Monday" tem `cv2_data_ini`/`cv2_data_fim` (ambos default=ontem; iguais = 1 dia);
  botão "Rodar pelo período (Monday)"; valida ini≤fim e teto de 31 dias. Grava 1
  registro consolidado no Histórico com o rótulo do período.
- **Multi-produto**: `_wildcard_Produto` acumula em LISTA (OR). ÁLBUM+FIGURINHA juntos →
  `["*286764*","*286765*"]` (o bookmark combinado foi removido pelo Pedro; antes só o
  álbum saía). GRANBON acumula com wildcard anterior em vez de sobrescrever; isolado
  segue string + `_alternativa_pos_wildcard` para negação.
- **Taxa de match (Hipátia)**: `_cruzar` grava `tel_lista`/`vendas_dia`/`taxa_match` no
  resultado + log "🔎 Match: X tel × Y vendas → Z clientes (N%)" e warning em 0 matches
  (alarme de normalização DDI/formato).
- **Relatório consolidado da Conversão**: `_record_conversao(rotulo, saida)` no app grava
  entrada tipo "conversão" no Histórico (persistida no talos_app_history.json) com
  campanhas/gravadas/falhas + resumo por campanha (métricas e taxa de match) — chamada
  nos dois workers (Monday → data; manual → "manual (arquivos)").

### 🧹 Varredura 2026-07-02 — melhorias de código/UX
- Engine: removidas 872 linhas mortas (`CAMPOS_VALIDOS`, `MESES_VALIDOS`,
  `meses_para_selecionar`); `_contar_linhas_csv()` deduplica o volume do `_envio`.
- App: Grimório Regra 4 (marcadores) e Regra 5 (limites) agora GERADOS de
  `carregar_bookmarks()`/`VOLUME_ALVO` — não divergem mais; `on_log` coalesce
  `page.update()` (máx ~7/s, `_last_ui_update`); histórico com trim em memória (500);
  `_refresh_historico` só reconstrói se a aba (idx 5) estiver montada; testes de
  conexão setam busy (CDP compartilhado); TODOS os guards de busy avisam via
  `_snack`; `_confirmar()` (AlertDialog + `show_dialog/pop_dialog`, com fallback)
  protege Excluir marcador e Limpar histórico; listas internas de Marcadores/Conversão
  com ALTURA FIXA (expand dentro de coluna rolável não ganha viewport no Flet);
  `forcar_id` morto removido.

### 📛 Nome do arquivo das bases (montar_referencia) — SEM Base Cluster (2026-07)
`montar_referencia` = `{Data} - {Canal} - {Rede} - {Name} - {ID}` (o texto do Base
Cluster foi REMOVIDO — deixava o nome longo demais e atrapalhava o download). O nome do
CSV extraído usa `montar_referencia(campanha)` DIRETO (não a coluna REFERÊNCIA, que é
fórmula e viria com o cluster). O ID (11+ dígitos) segue no fim → Hipátia/agendamento
continuam achando o item pelo nome. O SMS (reusa `montar_referencia`) também encurtou.

### 🚦 Monday API_TEMPORARILY_BLOCKED (rate limit / complexidade)
Bloqueio TEMPORÁRIO do lado do Monday (não é bug/token) quando muitas queries pesadas
rodam em curto período (ex.: várias Conversões/simulações seguidas). Vem como HTTP 200
com `errors[].extensions.code = API_TEMPORARILY_BLOCKED`. `monday_query` detecta
(`_monday_bloqueio`) + HTTP 429, faz backoff MODERADO (15/30s, poucas tentativas —
insistir prolonga o bloqueio) e, se persistir, levanta `MondayBloqueado` (RuntimeError)
com orientação ("aguarde ~15–30 min"). Solução: esperar; espaçar operações pesadas.

### ⚡ Buscar Campanhas → filtro server-side por data (janela ±15 dias)
`buscar_campanhas_fila(dias_antes=15, dias_depois=15)` filtra no MONDAY via
`query_params: {rules:[{column_id:"data", compare_value:[ini,fim], operator: between}]}`
— só baixa os itens da janela (ex.: 333 em 1 página) em vez de varrer o board todo.
Testado OK via GraphQL direto (a ressalva "date não filtra" era do MCP, não da API).
`_item_para_fila` faz a conversão+filtro de status; `_buscar_fila_completa` é o FALLBACK
(board inteiro) se o filtro por data falhar. Itens SEM data NÃO entram na janela.

### 📊 Frequência de disparos (Fase 1 — `frequencia_engine.py`)
Monitora saturação por celular. Log em **SQLite** (`frequencia.db`, ao lado do código):
`disparos(celular, canal, campanha_id, referencia, data, hora, registrado_em)`, índices em
`(celular,data)` e único em `(celular,campanha_id)` → reprocessar a mesma campanha NÃO
duplica (`INSERT OR IGNORE`). **Hook** no Talos logo após salvar a base extraída
(`registrar_disparo(todos, canal, id, ref, data, hora)`, non-fatal, import local p/ evitar
circular). Consultas: `frequencia(dias)`, `frequencia_de(cel)`, `distribuicao(dias,limite)`,
`cruzar_base(cels)` (quantos já saturados — para o alerta pré-envio da fase 2),
`estatisticas()`, `expurgar(dias=90)` (retenção/LGPD). `LIMITE_SEMANAL=3`.
Cobertura = o que o Hermes EXTRAI (PUSH/SMS; WhatsApp só se a base passar pelo Talos).
SQLite: usar `with closing(_conn()) as c:` + `c.commit()` — `with sqlite3.connect()` commita
mas NÃO fecha. Fases 1-3 completas (log, alerta+painel, custo).

### 🚨 Frequência — Fase 2 (alerta de excesso + painel "Frequência")
**Alerta de excesso** no Talos (`talos_engine_api.py`, no fluxo de extração, ANTES do hook
da Fase 1): `alerta = _freq.cruzar_base(todos, limite=_freq.LIMITE_SEMANAL, dias=7)` —
avaliado **antes** de `registrar_disparo` desta própria campanha (senão o alerta contaria a
campanha atual contra si mesma). Resultado guardado em `campanha["_freq_alerta"]`; loga
WARNING com contagem/percentual se `n_saturados>0`, senão INFO. `_record_history` (app)
funde esse alerta em `detalhes["alerta_frequencia"]` (rótulo em `_ENVIO_LABELS`) — aparece
no card do Histórico das extrações.
**Painel "Frequência"** (`_build_frequencia`/`_freq_render`, sidebar grupo "Monitoramento",
idx 8, ícone `MONITOR_HEART`): tiles (celulares no log, disparos, limite, saturados %),
barras de distribuição por faixa (1/2/3+) e lista dos top 30 por frequência — números
**mascarados** (`frequencia_engine.mascarar_celular`, ex. `9299•••01`) por privacidade,
badge vermelho se saturado. Botão "Expurgar antigos (>90d)" via `_confirmar` (não roda no
`_check` — tocaria o `frequencia.db` real; testado isolado com DB temporário).
Novas funções no engine: `mascarar_celular()`, `top_frequencia(dias,limite,top)`.
Validado: ordem alerta-antes-do-registro, idempotência, mascaramento (script de teste).

### 💰 Frequência — Fase 3 (custo acoplado à frequência)
No mesmo painel "Frequência" (não criou aba nova — os dados vêm do mesmo log): seção
"Custo acoplado à frequência" com tiles (custo total, disparos com custo, custo excedente,
% do custo é excedente) + 2 caixas (custo por canal / custo em excedente-duplicidade).
Engine (`frequencia_engine.py`): `CUSTO_CANAL = {"SMS":0.12,"WTP API":0.60,
"WTP EMERCADO":0.60,"PUSH":0.0}` (SMS via eMercado, WhatsApp via Invio, PUSH sem custo
rastreado); `custo_unitario(canal)` casa nome exato, senão por substring ("WTP"/"WHATSAPP"→
0.60, "SMS"→0.12). `custo_por_canal(dias)` / `custo_total(dias)` = gasto no log (ou só na
janela). `custo_excedente(dias,limite)` = a parte "argumento financeiro" da proposta: para
cada celular, ordena os disparos na janela (celular,data,hora,id) e soma o custo dos que
excedem a posição `limite` (ex.: o 4º disparo de um celular com limite=3) — quantifica o
gasto em disparo duplicado/baixa prioridade. Validado com cenário determinístico (celular
com 4 disparos SMS+SMS+PUSH+WTP → excedente = só o 4º, R$0,60; celular com 1 disparo →
sem excedente). `_freq_render` calcula `custo_total`/`custo_excedente` no mesmo try/except
de `stats/dist/top` (fallback zerado em erro, non-fatal).

### 🚀 Assistente de Instalação (`setup_wizard.py` + tela "Instalação")
Permite instalar/configurar o Hermes em QUALQUER computador — pedido do Pedro antes de
férias (22/07), para outros operadores rodarem o Hermes nas próprias máquinas. Motivo
para existir: o app tinha vários caminhos hardcoded na conta do Pedro (só funcionava no
PC dele) e nenhum jeito de outra pessoa configurar credenciais sem editar código/env vars
manualmente.

**Portabilidade corrigida** (sem isso o wizard não bastaria):
- `talos_engine_api.py`: `PASTA_BASE` agora é `Path(__file__).parent / "campanhas"` (era
  path absoluto `C:\Users\pedro.guedes\...`); path do `--dump` idem.
- `talos_app.py`: `CHROME_ATALHO` agora vem de `setup_wizard.caminho_atalho_chrome()`
  (resolve o Desktop do usuário ATUAL via registro — `pasta_desktop()`, cobre Desktop
  redirecionado p/ OneDrive; antes era fixo no Desktop do Pedro).
- `Hermes.vbs`: não hardcoda mais o caminho do `pythonw.exe` (variava por instalação) —
  agora chama `pythonw.exe` puro e deixa o Windows resolver via PATH (funciona se o Python
  foi instalado com "Add to PATH", padrão do instalador oficial); se falhar, mostra MsgBox
  explicando o que fazer, em vez de simplesmente não abrir nada.
- `talos-app.bat`/`talos.bat`: `cd /d "%~dp0"` (pasta do próprio .bat) em vez de path fixo.
- Confirmado: `grep pedro.guedes` em `*.py *.vbs *.bat` → zero ocorrências.

**`setup_wizard.py`** (só lógica, sem UI — mesmo padrão dos outros motores):
- `CREDENCIAIS` — lista com `{var, label, obrigatorio, senha, ajuda}` para os 8 env vars
  que os motores já leem: `MONDAY_API_TOKEN` (único `obrigatorio=True` — sem ele nada
  funciona), `CMS_USER`/`CMS_PASSWORD` (recomendado, PUSH), `QLIK_USER`/`QLIK_PASSWORD`
  (opcional, relogin automático), `GC_USER`/`GC_PASSWORD` (opcional, só referência — login
  do eMercado é manual), `ANTHROPIC_API_KEY` (opcional — Íris pode usar Claude Code).
- `salvar_credencial(var, valor)` — `os.environ[var]=valor` (processo atual, testa sem
  reiniciar) + `setx var valor` (persiste em `HKCU\Environment` — processos NOVOS já leem).
  **Validado de ponta a ponta**: gravei uma var de teste, confirmei no registro via
  `winreg` (bypassa cache de shell), depois removi (`[Environment]::SetEnvironmentVariable`,
  `'User'`, `$null`). A ausência num "processo novo" do Bash tool é só cache da própria
  ferramenta (reaproveita o shell) — não reflete o comportamento real do Windows.
- `pasta_desktop()` — lê `HKCU\...\User Shell Folders\Desktop` do registro (cobre
  redirecionamento p/ OneDrive); fallback `Path.home()/"Desktop"`.
- `criar_atalho_chrome()` — cria `Talos.lnk` via PowerShell (`New-Object -ComObject
  WScript.Shell` → `CreateShortcut`), sem precisar de `pywin32`. Aponta pro Chrome
  instalado (`localizar_chrome()`, 3 caminhos candidatos) com
  `--remote-debugging-port=9222 --user-data-dir=<PASTA_PERFIL_DEBUG>` — perfil DEDICADO
  em `%LOCALAPPDATA%\Hermes\ChromeDebugProfile` (não usa o Chrome pessoal do operador;
  evita conflito e mistura de sessões). **Validado isolado** (monkeypatch de destino/perfil
  p/ pasta temp — NUNCA testado contra o `Talos.lnk` real do Pedro, que já tem sessões
  logadas): `.lnk` criado, `TargetPath`/`Arguments` lidos de volta via COM conferem.
- `chrome_debug_ativo()` — `GET http://127.0.0.1:9222/json/version` (a porta CDP responde?).
- `status_geral()` — panorama consumido pela tela: credenciais ok/faltando, Chrome
  instalado, atalho existe, debug ativo agora.

**Tela "Instalação"** (`_build_instalacao`/`_wiz_render` em `talos_app.py`, sidebar grupo
"Primeiros passos" no TOPO, idx 9, ícone `ROCKET_LAUNCH`): 3 seções — (1) Credenciais (um
`TextField` por item de `CREDENCIAIS`, senha mascarada quando `senha=True`, selo
configurado/obrigatório-faltando/opcional, botão "Salvar credenciais preenchidas" ignora
campos vazios); (2) Chrome de depuração (checklist Chrome instalado/atalho existe/debug
ativo + botão "Criar/recriar atalho"); (3) Testes de conexão (reusa `self.testar_monday()`/
`self.testar_qlik()` já existentes — sem duplicar lógica) + mini-console dedicado.
**Auto-abertura**: se `MONDAY_API_TOKEN` ausente, `_build()` navega pra idx 9 em vez da
Central (`self._wiz_pendente`, calculado 1x em `_build()`); bolinha âmbar no item da
sidebar (`_nav_item(..., aviso=True)`) enquanto pendente.
**Bug evitado (2ª ocorrência do mesmo padrão)**: a tela usa mini-console próprio — sem
isso, `_console_box_mini()` sobrescreveria `self._mini_console_lv` e orfanaria o console
da Central (mesmo bug já corrigido uma vez p/ a Conversão). Generalizei
`_console_box_mini(dedicado, attr="_conv_console_lv")` — cada tela dedicada passa seu
próprio nome de atributo (`attr="_wiz_console_lv"` aqui) em vez de um nome fixo só p/
Conversão. `_navegar` idx==9 registra `(_mini_console_lv, _wiz_console_lv)` como sinks.
**`_check`**: exercita a tela + `_wiz_render()` + `_wiz_salvar_credenciais()` com campos
vazios (no-op seguro). NÃO chama `_wiz_criar_atalho()` real nem `_freq_expurgar()` real no
smoke test — ambos têm efeito colateral em arquivos/registro reais fora do sandbox de teste.
**Novo doc**: `INSTALACAO.md` — guia p/ quem só USA o Hermes (Python+Chrome manuais, depois
o assistente cuida do resto); `README.md` ganhou um pointer pra ele no topo.

### 🗓️ Filtro de data → usar Data Mov
`Mes Ano Mov` não existe como field bruto (é expressão do Master Calendar).
`Mes Mov` existe mas **NÃO propaga** para BASE DE NÚMEROS (campo derivado sem ligação direta).
`Ano Mov` propaga, mas sem granularidade de mês.
**Solução correta:** selecionar datas individuais em `Data Mov` (campo raiz em VENDA_CABEC).
Método: `selecionar_por_data_mov()` — converte serial Qlik → date Python → seleciona os dias.

### ✅ Cliente Cadastrado → GetField + SelectValues
Campo direto em tabela CLIENTE. `GetField("Cliente Cadastrado") + SelectValues(["Sim"])` funciona.
`CLIENTES CADASTRADOS` → `["Sim"]` | `CLIENTES IDENTIFICADOS` → `["Sim", "Não"]`

### 📇 CADASTRO COMPLETO / INCOMPLETO → campo "Campos Op Preenc Cli"
Regra 9, campo **`Campos Op Preenc Cli`** (rótulo Qlik "Campos Op. Preenc. Cli."; o rótulo
≠ nome do campo, sem pontos). Valor completo (texto EXATO — `Gênero`, `Nº`, espaço duplo em
`CEP,  End`) em `PREENC_CADASTRO_COMPLETO` / campo em `CAMPO_PREENC_CLI`.
- **COMPLETO**: regex `CADASTR\w*\s+COMPLET` → seleciona a opção completa (`selecionar_valores`,
  qText exato). Validado ao vivo.
- **INCOMPLETO**: regex `CADASTR\w*\s+INCOMPLET` → chave `..._alternativa` no laço → seleciona
  a completa e aplica **SelectAlternative** (fica com todas as outras = incompletos).
  Checado ANTES do COMPLETO (if/elif); `\s+COMPLET` já não casaria "INCOMPLET", mas a ordem garante.

### 🛒 GRANBON → Wildcard no campo Produto
Campo `Produto` em PARCEIRO_PRODUTO. Usar wildcard `*GRANBON*` via método `selecionar_wildcard()`.
`NÃO COMPRARAM GRANBON` → aplica wildcard + `selecionar_alternativa("Produto")`.

### 🚫 Filterpane GetListObjectData → não funciona
Filhos de filterpane não têm `qListObjectDef` próprio. GetListObjectData sempre retorna
"Sub object path not found" — tanto no filho quanto no pai (PDYXB) com qualquer path.
Diagnóstico completo: `memory/context/qlik-filterpane-investigacao.md`

### 🔖 Bookmarks de produto → ApplyBookmark primeiro
Produtos resolvidos via marcadores publicados no Qlik (`TALOS_*`), aplicados via
`aplicar_bookmark(qId)` ANTES dos demais filtros.
**Regra 4 agora é DATA-DRIVEN**: as regras (nome, qid, condicoes, excluir, prioridade, ativo)
ficam em `bookmarks.json` (criado do seed `_BOOKMARKS_SEED_DEF` se faltar). O motor resolve via
`_resolver_bookmark(c)`; funções `carregar_bookmarks()`/`salvar_bookmarks()`.
Modelo de gatilho: condicoes = lista de condições (OR); cada condição = grupos que coexistem (AND);
grupo = sinônimos (OR). `excluir` = termos que bloqueiam (ex.: PET_SHOP exclui PETISCOS).
Migração validada: 0 divergências em 3731 clusters vs a cadeia if/elif antiga.
**Gerência pelo app**: aba MARCADORES (CRUD + 'Buscar do Qlik' via `listar_bookmarks_qlik` +
testador de interpretação). Pedro adiciona/edita marcadores sem mexer no código.
`BOOKMARKS_PRODUTO` (dict no script) ainda existe como fonte dos qids do seed.
Produtos sem bookmark (MERCEARIA, AÇOUGUE, CHOCOLATE, LIMPEZA isolada) usam filtro direto (fallback, no código).

### 📲 Agendamento SMS → eMercado (Gestor de Campanhas)
`processar_agendamento_sms(camp, finalizar=False)` + `sms_agendar_campanha(...)` no engine.
Plataforma: `https://gc.emercado.digital` (wizard de página única `/Campaign/Create`, 5 etapas).
- **Login automático é BLOQUEADO** pela plataforma (trava em "Entrando..."). Igual Qlik/CMS:
  o Hermes reaproveita a **sessão ativa do Chrome de debug (9222)**. Pedro loga 1x manual.
- Credenciais (só para referência/futuro): env `GC_USER` / `GC_PASSWORD`.
- Roteamento no app "Iniciar Processo": BASE ANALISADA + canal **SMS → eMercado**, **PUSH → CMS**.
- Seletores: Nome `#nameCampaign`; datas `#dateStartInput`/`#dateEndInput` (bootstrap-datepicker:
  `.datepicker-switch`, `th.prev/next`, `td.day`); horas `#timeStartInput`/`#timeEndInput`
  (jQuery **clockpicker**: ticks `.clockpicker-hours/.clockpicker-minutes .clockpicker-tick` por texto —
  horas "00","1".."23", minutos "00","05".."55"); canal `a.btn-outline.btn-block` texto "SMS";
  provedor sempre "SMS Marketing Short"; audiência modal `#audienceName`+`#audienceFile`(input file),
  botão "Criar", depois "Atualizar Lista" (polling) e marca o checkbox da linha com o ID Monday;
  mensagem `#message`; finaliza em "Criar Campanha".
- **Regra fixa:** Hora Fim = sempre 22:00. Nome da campanha E da audiência = REFERÊNCIA do Monday.
- **FLUXO ATIVO** (`finalizar=True` no `_processar_selecionadas_async`): clica em "Criar Campanha"
  na Revisão, confirma pelo redirect p/ a lista e o motor atualiza o status Monday → ENVIADO.
  (`finalizar=False` ainda existe p/ teste: para na Revisão e deixa a aba aberta.)
- Cliques em botões jQuery (Criar Audiência, Atualizar Lista, Criar Campanha) exigem clique REAL
  do Playwright (não JS). Polling da audiência: 10s + clique real em "Atualizar Lista", até 12x.
- **Datepicker (`_gc_set_date`)**: o bootstrap-datepicker mantém 3 views (dias/meses/anos) no
  mesmo dropdown, cada uma com `.datepicker-switch`/`th.next`/`th.prev` → o modo estrito do
  Playwright acha 3 elementos e recusa o clique. Correção: escopar tudo à view de DIAS
  (`dp.locator('.datepicker-days')`) + `.first`. Só disparava quando precisava NAVEGAR de mês
  (ex.: alvo em mês futuro) — por isso passava em campanhas do mês corrente e falhava nas outras.
- **Caracteres especiais → ASCII (`_ascii_seguro`)**: o eMercado REJEITA silenciosamente
  `—`, `·`, `ª`, acentos no nome da audiência/campanha — a audiência nem é criada e a lista
  fica vazia (visto em `sms_3_audiencia_falha.png`, campanha 12386004848 "5ª CORRIDA … —
  SAUDABILIDADE … · SÁBADO"). Correção: `#nameCampaign`, `#audienceName` e o NOME do arquivo
  enviado (`base_<id>.csv`, via `set_input_files` por buffer) usam `_ascii_seguro()` (NFKD →
  ASCII, pontuação→espaço). O ID Monday sobrevive (é por ele que casamos a linha via
  `_gc_marcar_audiencia`). A mensagem ao cliente NÃO é sanitizada. Também usamos a busca
  "Pesquise pela audiência…" filtrando pelo ID antes do polling (best-effort). O nome que
  aparece no eMercado fica sem acento, mas continua legível e rastreável pelo ID.

→ Processos detalhados: `memory/projects/talos-processos.md`
