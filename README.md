# Hermes — Plataforma de Automação de CRM

> 💡 **Instalando num computador novo?** Veja **[INSTALACAO.md](INSTALACAO.md)** —
> guia rápido para quem vai só USAR o Hermes (app gráfico). Este README é a
> referência técnica do projeto (arquitetura, motores, aprendizados).

**Hermes** é uma aplicação de desktop (Python + [Flet](https://flet.dev)) que
automatiza o ciclo completo de campanhas de CRM do Grupo Nova Era Supermercados:
**criar** a mensagem, **extrair** o público e **agendar** o disparo, e depois
**medir** quanto ele converteu — tudo a partir de uma única interface, sem
depender de várias ferramentas soltas.

Por trás da interface (`talos_app.py`) rodam três motores independentes:

| Motor | Arquivo | Faz o quê |
|---|---|---|
| **✦ Íris** | `iris_engine.py` | Gera mensagens (SMS/PUSH/WhatsApp) com IA e cria as campanhas como itens "A FAZER" no Monday. |
| **🤖 Talos** | `talos_engine_api.py` | Lê a campanha planejada no Monday, interpreta o público-alvo (texto livre), extrai a base no Qlik Sense e agenda o disparo (CMS Zeuss / eMercado). |
| **🔬 Hipátia** | `hipatia_engine.py` | No dia seguinte, cruza a base de vendas com a lista de cada disparo e grava a conversão (clientes, faturamento, cashback) de volta no Monday. |

Dois módulos de apoio:

| Módulo | Arquivo | Faz o quê |
|---|---|---|
| **📊 Frequência** | `frequencia_engine.py` | Monitora quantos disparos cada celular recebeu na semana — alerta de saturação antes do envio e custo de disparo duplicado. |
| **🚀 Assistente de Instalação** | `setup_wizard.py` | Configura credenciais, atalho do Chrome de depuração e testes de conexão num computador novo. |

---

## Arquitetura

```
                          ┌──────────────────────────┐
                          │      Monday.com          │
                          │ CALENDARIO PLANEJAMENTO   │
                          │          CRM              │
                          └───────────┬──────────────┘
                                      │
              ┌───────────────────────┼───────────────────────┐
              │                       │                       │
        ✦ ÍRIS cria            🤖 TALOS extrai            🔬 HIPÁTIA mede
        (IA → mensagem    e agenda (Qlik Engine API   (cruza vendas × disparos,
        → item "A FAZER")  + CMS Zeuss / eMercado)      grava conversão)
              │                       │                       │
              └───────────────────────┴───────────────────────┘
                                      │
                          status do item avança no board
```

**Integrações:**
- **Monday.com** — GraphQL direto (`api.monday.com/v2`), sem MCP.
- **Qlik Sense** — Engine API via WebSocket/JSON-RPC (sem Selenium/tela).
- **CMS Zeuss** (PUSH) / **eMercado** (SMS) — automação de navegador (Playwright),
  reaproveitando a sessão de um Chrome dedicado (porta de depuração 9222).
- **Anthropic (Claude)** — geração de mensagens na Íris; ou, alternativamente,
  o **Claude Code** local (sem precisar de chave de API).

---

## Instalação rápida (desenvolvimento)

```bash
pip install -r requirements.txt
python talos_app.py          # abre o Hermes
python talos_app.py --check  # smoke test (valida a UI sem abrir janela)
```

Para instalar num computador de operação (sem editar código), veja
**[INSTALACAO.md](INSTALACAO.md)** — o próprio Hermes tem uma tela
**Instalação** que pede as credenciais e cria o atalho do Chrome sozinho.

### Credenciais (variáveis de ambiente)

| Variável | Uso | Obrigatória? |
|---|---|---|
| `MONDAY_API_TOKEN` | Ler/escrever no board do Monday | **Sim** |
| `CMS_USER` / `CMS_PASSWORD` | Agendar PUSH no CMS Zeuss | Recomendada |
| `QLIK_USER` / `QLIK_PASSWORD` | Relogin automático no Qlik | Opcional |
| `GC_USER` / `GC_PASSWORD` | Referência (login do eMercado é manual) | Opcional |
| `ANTHROPIC_API_KEY` | Geração de mensagens via API (Íris) | Opcional — dá pra usar Claude Code |

---

## Uso via CLI (motor Talos, sem a interface)

```bash
# Testar conectividade com o Qlik Engine
python talos_engine_api.py --ping

# Listar campanhas PLANEJADO CRM (sem abrir o Qlik)
python talos_engine_api.py --dry-run

# Processar uma campanha específica
python talos_engine_api.py --campanha ID_DO_ITEM

# Processar todas as campanhas PLANEJADO CRM
python talos_engine_api.py
```

---

## Grimório de Clusters (interpretação de público-alvo)

O `Base Cluster` é texto livre no Monday, interpretado pelo Talos em ~9 regras.
A lista completa e sempre atualizada vive na aba **Grimório** dentro do próprio
Hermes (gerada a partir do código e do `bookmarks.json`). Resumo:

| Termo no cluster | Regra | Campo/efeito no Qlik |
|---|---|---|
| CLIENTES CADASTRADOS / IDENTIFICADOS | 1 — Identificação | `Cliente Cadastrado` |
| N MESES / N DIAS | 2 — Período | `Data Mov` (últimos N dias) |
| SEM COMPRA(S) N DIAS | 2 — Inatividade | `Qtd Dias Sem Venda Cli Rede` (SelectAlternativa) |
| Bandeira/loja no Monday | 3 — Rede/Loja | `Rede Preferida` / `Loja Preferida` |
| Nome de produto (ex.: AÇOUGUE, VINHOS...) | 4 — Produto | Bookmark publicado no Qlik (`bookmarks.json`) ou filtro direto |
| ALTO GRAU | 5 — Fidelidade | Hierarquia Hera→Poseidon→Hades→Atena→Apollo |
| ATIVOS / RISCO DE PERDER / RECUPERADOS... | 6 — Churn | `Churn Cli Rede` |
| ATACADO | 7 — Tipo de compra | `Tipo Compra` |
| CORRIDA BV / BASE DESAFIO... | 8 — Base externa | Talos sinaliza e pula (processo manual) |
| CADASTRO (IN)COMPLETO | 9 — Campos preenchidos | `Campos Op Preenc Cli` |

Os marcadores de produto (regra 4) são geridos pela aba **Marcadores** do
Hermes — sem precisar editar código.

---

## Aprendizados técnicos críticos

### Filtro de data — usar `Data Mov`, nunca `Mes Mov`
`Mes Ano Mov` é expressão do Master Calendar (não existe como campo bruto).
`Mes Mov` existe mas **não propaga** para a base de números. `Data Mov` é o
campo raiz em `VENDA_CABEC` — a única solução validada em produção.

### Filterpane `GetListObjectData` — não funciona
Filhos de filterpane são "static children": a definição `qListObjectDef` vive
no pai, não no filho. Ver `memory/context/qlik-filterpane-investigacao.md`.

### Nome do arquivo da base — sem o Base Cluster
`{Data} - {Canal} - {Rede} - {Name} - {ID}` — o texto do cluster foi removido
do nome (deixava o arquivo grande demais e travava uploads/downloads).

### Regra crítica da Hipátia — filtrar pela data do disparo
Cruzar a lista de uma campanha contra a base de vendas SEM filtrar pela data
exata do disparo infla as métricas em até 4×. A Hipátia sempre filtra a base
primária pela data antes de cruzar.

---

## Estrutura de arquivos

```
talos_app.py            ← interface gráfica (Flet) — "Hermes"
talos_engine_api.py      ← motor Talos (Monday + Qlik Engine API + CMS/eMercado)
hipatia_engine.py         ← motor Hipátia (conversão pós-disparo)
iris_engine.py             ← motor Íris (geração de mensagens + criação no Monday)
frequencia_engine.py        ← monitoramento de frequência/saturação de disparos
setup_wizard.py               ← assistente de instalação (credenciais, atalho Chrome)
bookmarks.json           ← marcadores de produto (editável pela aba Marcadores)
requirements.txt
Hermes.vbs / talos-app.bat  ← launchers (oculto / com console de debug)
INSTALACAO.md            ← guia de instalação para operadores
memory/
  context/                ← investigações técnicas (Qlik, filterpane, grimório)
```

---

*"Que a automação esteja com você." — Hipátia 🐈‍⬛*
