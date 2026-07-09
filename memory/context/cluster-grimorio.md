# Grimório do Cluster — O que o Talos reconhece

Referência completa do `interpretar_cluster()` em `talos_engine_api.py`.
Atualizado em 2026-05-15.

O Talos lê o texto livre do **Base Cluster** no Monday e converte em filtros Qlik
através de **8 regras sequenciais**. O texto é normalizado para **MAIÚSCULAS** antes
da detecção — portanto a busca é case-insensitive.

---

## Regra 1 — Identificação do cliente

| Cluster contém | Filtro `Cliente Cadastrado` |
|---|---|
| `NÃO CADASTRADOS` / `NAO CADASTRADOS` | `["Não"]` |
| `CLIENTES IDENTIFICADOS` | `["Sim", "Não"]` (ambos) |
| (qualquer outro caso — padrão) | `["Sim"]` |

A ordem importa: `NÃO CADASTRADOS` é checado primeiro porque é mais específico.

---

## Regra 2 — Período (janela de dias em Data Mov)

| Padrão no cluster | Comportamento |
|---|---|
| `SEM COMPRAS N DIAS` / `SEM COMPRA N DIAS` | Seleciona valores `< N` em `Qtd Dias Sem Venda Cli Rede` e inverte com `SelectAlternativa` → clientes com ≥ N dias sem comprar |
| `SEM COMPRAS EM <MÊS>` | `Mes Ano Mov_alternativa = ["<MÊS>"]` (inverso do mês citado) |
| `N MESES` | `dias_data_mov = N × 30` (janela [hoje−N·30, hoje]) |
| `N DIAS` isolado | `dias_data_mov = N` |
| `90 DIAS` (fallback explícito) | `dias_data_mov = 90` |
| (sem menção a tempo) | Sem filtro de período |

**Período + inatividade combinam:** `N MESES`/`N DIAS` e `SEM COMPRA N DIAS` podem coexistir no
mesmo cluster (ex.: `3 MESES ... SEM COMPRA 15 DIAS`). Nesse caso aplica os dois, com o período
(`dias_data_mov`) **antes** da inatividade (`Qtd Dias Sem Venda Cli Rede`).

---

## Regra 3 — Rede ou Loja

O Talos verifica na seguinte ordem:
1. **Grupo de lojas** (`LOJA_GRUPO_MAP`) — keyword que representa múltiplas lojas simultaneamente
2. **Loja individual** (`LOJA_MAP`) — keyword que representa uma loja única
3. **Rede Preferida** — fallback: usa o campo Rede do Monday

### Grupos de lojas reconhecidos (`LOJA_GRUPO_MAP`)

| Keyword no cluster | Lojas selecionadas |
|---|---|
| `LOJAS ATACK` | 54 - Superatacado Max Teixeira, 55 - Superatacado Dom Pedro, 56 - Superatacado Coroado, 57 - Superatacado Nova Era Torres 2, 58 - Superatacado Nova Era Nilton Lins |
| `LOJAS EX-ATACK` | (mesmas 5 lojas acima) |

### Lojas individuais reconhecidas (`LOJA_MAP` — 29 entradas)

| Keyword no cluster | `Loja Preferida` no Qlik |
|---|---|
| `FLORES` | `10 - Superatacado - Flores` |
| `GRANDE CIRCULAR` | `11 - Superatacado - Grande Circular` |
| `DJALMA` | `12 - Patio Gourmet Djalma` |
| `VIA NORTE` | `13 - Superatacado - Via Norte` |
| `VIVER MELHOR` | `18 - Viver Melhor` |
| `ADRIANOPOLIS` / `ADRIANÓPOLIS` | `20 - Patio Gourmet Adrianopolis` |
| `MORADA DO SOL` | `22 - Patio Gourmet Morada Sol` |
| `AV. BRASIL` | `26 - Mercantil Nova Era Brasil` |
| `JATUARANA` | `27 - Mercantil Nova Era Jatuar` |
| `IMIGRANTES` | `28 - Mercantil Nova Era Imigra` |
| `TORRES` | `31 - Superatacado - Torres` |
| `CENTRO` | `32 - Superatacado - Centro` |
| `BARREIRA` | `33 - Superatacado - Barreira` |
| `SILVES` | `34 - Superatacado - Silves` |
| `CIDADE DE DEUS` | `35 - Superatacado - Cid. Deus` |
| `C.PONTE` | `36 - Superatacado - C. Ponte` |
| `JARDIM` | `39 - Mercantil Nova Era Ltda` |
| `CANTUARIA` | `41 - Mercantil Nova Era Cantuaria` |
| `SANTA TEREZA` | `43 - Mercantil Nova Era Santa Tereza` |
| `PONTA NEGRA` | `44 - Mercantil Nova Era Ltda` |
| `ALVORADA` | `52 - Superatacado - Alvorada` |
| `CIDADE NOVA` | `53 - Mercantil Nova Era Ltda Cid No` |
| `MAX TEIXEIRA` | `54 - Superatacado Max Teixeira` |
| `DOM PEDRO` | `55 - Superatacado Dom Pedro` |
| `COROADO` | `56 - Superatacado Coroado` |
| `PARQUE 10` | `57 - Superatacado Nova Era Torres 2` |
| `NILTON LINS` | `58 - Superatacado Nova Era Nilton Lins` |
| `COMPENSA` | `7 - Superatacado - Compensa` |

### Redes reconhecidas (`REDE_MAP` — via campo do Monday, não pelo texto do cluster)

| Rede no Monday | `Rede Preferida` no Qlik |
|---|---|
| `MANAUS` | `5 - Nova Era Manaus` |
| `BOA VISTA` | `7 - Nova Era Boa Vista` |
| `PORTO VELHO` | `8 - Nova Era Porto Velho` |
| `PÁTIO GOURMET` | `2 - Patio Gourmet` |

---

## Regra 4 — Produtos

A detecção opera em duas camadas:

1. **Bookmarks publicados no Qlik** (`ApplyBookmark`) — para combinados complexos e categorias com regras especiais
2. **Filtro direto por campo** (fallback) — quando não há bookmark para o cluster pedido

### 4a. Combinados (ordem de precedência alta → baixa)

| Cluster contém | Bookmark |
|---|---|
| `VINHOS` + `CHOCOLATES` | `TALOS_VINHOS_CHOCOLATES` |
| `VINHOS` + `QUEIJOS` | `TALOS_VINHOS_QUEIJOS` |
| `FLV` + `SAUDABILIDADE` (ou sinônimos) | `TALOS_FLV_SAUDABILIDADE` |
| `MERCEARIA` + `BEBIDAS` (qualquer forma) | `TALOS_MERCEARIA_BEBIDAS` |
| `MERCEARIA` + `FLV` | `TALOS_MERCEARIA_FLV` |
| `MERCEARIA` + `AÇOUGUE` | `TALOS_MERCEARIA_AÇOUGUE` |
| `MERCEARIA` + `LATICÍNIOS` (ou `FRIOS`) | `TALOS_MERCEARIA_LATICINIOS` |
| `LATICÍNIOS` (ou `FRIOS`) + `BOMBONIERE` (ou `CHOCOLATE`/`PÁSCOA`) | `TALOS_LATICINIOS_BOMBONIER` |
| `BOMBONIER` (ou `CHOCOLATE`/`PÁSCOA`) + `SORVETES` | `TALOS_BOMBONIER_SORVETE` |
| `PADARIA` + `LANCHONETE` (ou `FOOD STATIONS`) | `TALOS_PADARIA_LANCHONETE` |
| `AÇOUGUE` + `PADARIA` | `TALOS_AÇOUGUE_PADARIA` |
| `AÇOUGUE` + `FLV` | `TALOS_AÇOUGUE_FLV` |
| `AÇOUGUE` + `SAUDABILIDADE` (ou `FITNESS`/`SAUDÁVEL`/`PROTEICOS`/`LÁCTEOS`) | `TALOS_AÇOUGUE_SAUDABILIDADE` |
| `AÇOUGUE` + `BEBIDAS` + `FRIOS` (ou `LATICÍNIOS`) | `TALOS_AÇOUGUE_BEBIDAS_FRIOS` |
| `KIT FUTEBOL` — ou — `AÇOUGUE` + `BEBIDAS` + `SALGADINHOS` | `TALOS_KIT_FUTEBOL` |
| `PETISCOS`/`PETISCO` — ou — `CONVENIÊNCIA` (ou `CONVENIENCIA`) + `SALGADINHOS` | `TALOS_PETISCOS` (nota: `PET_SHOP` ignora quando há PETISCOS) |
| `AÇOUGUE` + `BEBIDAS ALCOOLICAS` | `TALOS_AÇOGUE_BEBIDAS_ALCOOLICAS` |
| `AÇOUGUE` + `PEIXARIA` (ou `PEIXE`/`PEIXES`) | `TALOS_AÇOUGUE_PEIXARIA` |
| `PEIXARIA` (ou `PEIXE`/`PEIXES`) + `BEBIDAS ALCOOLICAS` | `TALOS_PEIXARIA_BEBIDAS_ALCOOLICAS` |
| `PERFUMARIA` + `CHOCOLATE` (ou `BOMBONIERE`/`PÁSCOA`) | `TALOS_PERFUMARIA_CHOCOLATE` |
| `PERFUMARIA` + `LIMPEZA` | `TALOS_PERFUMARIA_LIMPEZA` |
| `KIT NAMORADOS` — ou — `FLORICULTURA` + `ADEGA` + `CHOCOLATE` | `TALOS_KIT_NAMORADOS` |
| `ADEGA` + `IMPORTADOS` | `TALOS_ADEGA_IMPORTADOS` |
| `ALBUM` + `FIGURINHA` (ambos no cluster) | `TALOS_ALBUM_FIGURINHAS_COPA` (Copa 2026 — álbum + figurinhas) |

### 4b. Individuais (bookmark publicado)

| Cluster contém | Bookmark |
|---|---|
| `PERFUMARIA` | `TALOS_PERFUMARIA` |
| `BEBIDAS ALCOOLICAS` / `BEBIDAS ALCOÓLICAS` / `BEBIDA ALCOÓLICA` | `TALOS_BEBIDAS_ALCOOLICAS` |
| `ADEGA` | `TALOS_ADEGA` |
| `CONFEITARIA` | `TALOS_CONFEITARIA` |
| `BAZAR` / `ELETRO` | `TALOS_BAZAR_ELETRO` |
| `FLV` | `TALOS_FLV` |
| `FRALDAS` / `FRALDA` / `FRAUDAS` / `FRAUDA` (erro comum de digitação) | `TALOS_FRALDAS` |
| `INFANTIL` | `TALOS_INFANTIL` |
| `SAUDABILIDADE` / `SAUDÁVEL` / `SAUDAVEL` / `FITNESS` / `LACTEOS` / `LÁCTEOS` / `PROTEICOS` | `TALOS_SAUDAVEL` |
| `CHOCOLATE` / `CHOCOLATES` / `PASCOA` / `PÁSCOA` / `BOMBONIER` / `BOMBONIERE` | `TALOS_CHOCOLATE` |
| `CAFETEIRA` | `TALOS_CAFETEIRA` |
| `CAFÉ` / `CAFE` (sem "CAFETEIRA") | `TALOS_CAFE` |
| `MERENDEIRA` | `TALOS_MERENDEIRA` |
| `COMIDA CONGELADA` / `CONGELADO` / `CONGELADOS` / `CONGELADA` | `TALOS_COMIDA_CONGELADA` |
| `PET` | `TALOS_PET_SHOP` |

### 4c. Fallback — filtro direto (sem bookmark publicado)

| Cluster contém | Filtro aplicado |
|---|---|
| `ALBUM` / `ÁLBUM` / `ALBUNS` / `ÁLBUNS` | wildcard `Produto LIKE *286764*` (Copa 2026 — código do álbum) |
| `FIGURINHA` / `FIGURINHAS` | wildcard `Produto LIKE *286765*` (Copa 2026 — código das figurinhas) |
| `MERCEARIA` | `Nome Departamento = ["MERCEARIA"]` |
| `AÇOUGUE` / `ACOUGUE` / `CARNE` (isolado, sem combinado acima) | `Nome Departamento = ["ACOUGUE"]` |
| `LIMPEZA` (isolada, sem PERFUMARIA) | `Nome Departamento = ["LIMPEZA"]` |
| `FRIOS` / `LATICINIOS` / `LATICÍNIOS` / `LATICIONIOS` | `Nome Departamento = ["FRIOS & LATICINIOS"]` |
| `BEBIDAS` (sem ALCOOLICAS explícito) | `Nome Departamento = ["BEBIDAS"]` |
| `PEIXARIA` / `PEIXE` / `PEIXES` | `Nome Departamento = ["PEIXARIA"]` |
| `FOOD STATIONS` / `FOOD STATION` / `LANCHONETE` / `LANCHONETES` | `Nome Departamento = ["FOOD STATIONS"]` |
| `SORVETE` / `SORVETES` | `Nome Secao = ["SORVETE"]` |
| `ENERGÉTICOS` / `ENERGETICOS` / `ENERGÉTICO` / `ENERGETICO` | `Nome Secao = ["ENERG. & ISOTONICOS"]` |
| `CONVENIÊNCIA` / `CONVENIENCIA` | `Nome Secao = ["CONVENIENCIA"]` |

### 4d. GRANBON (wildcard especial)

| Cluster contém | Comportamento |
|---|---|
| `GRANBON` | `Produto LIKE *GRANBON*` (wildcard via `selecionar_wildcard`) |
| `NÃO COMPRARAM GRANBON` | Aplica wildcard + `SelectAlternativa` (inverte) |

---

## Regra 5 — Alto Grau (volume dinâmico)

| Cluster contém | Comportamento |
|---|---|
| `ALTO GRAU` (explícito) | Sinaliza para acionar `selecionar_alto_grau` |

Mas o Alto Grau também é acionado **automaticamente** sempre que o volume pré-extração ultrapassar o limite do canal:

| Canal | Volume máximo antes de acionar Alto Grau |
|---|---|
| PUSH | 90.000 |
| SMS | 20.000 |
| WTP API | 2.000 |
| WTP EMERCADO | 20.000 |

Hierarquia (sobe um grau por vez até bater o teto, depois recua um nível):
`Hera → Poseidon → Hades → Atena → Apollo`.

---

## Regra 6 — Churn (engajamento)

| Cluster contém | `Churn Cli Rede` |
|---|---|
| `ATIVOS` / `ATIVO` | `["Novo", "Recorrente", "Recuperado"]` (qNums 0, 1, 2) |
| `RISCO DE PERDER` / `RISCO DE PERDA` | `["Risco de Perda", "Alto Risco de Perda"]` |
| `RECORRENTES` / `RECORRENTE` | `["Recorrente"]` |
| `RECUPERADOS` / `RECUPERADO` | `["Recuperado"]` |
| `CLIENTES PERDIDOS` / `CLIENTES PERDIDAS` | `["Perdido"]` |
| `CLIENTES NOVOS` / `NOVO CLIENTE` | `["Novo"]` |

Detalhe técnico: o campo é selecionado via `qIsNumeric: True` usando os qNums
hardcoded (Novo=0, Recorrente=1, Recuperado=2, Risco=3, Alto Risco=4, Perdido=5).

---

## Regra 7 — Tipo de compra

| Cluster contém | Filtro |
|---|---|
| `ATACADO` | `Tipo Compra = ["Atacado"]` |

---

## Regra 8 — Bases externas (processo manual — Talos pula)

Quando o cluster contém qualquer das palavras-chave abaixo, o Talos **não** processa
no Qlik (sinaliza `_base_externa = True` e passa para a próxima campanha):

- `CORRIDA BV` / `CORRIDA BOA VISTA`
- `PARTICIPANTES CORRIDA` / `INSCRITOS CORRIDA`
- `PATROCINADORES CORRIDA`
- `BASE DESAFIO`

---

## Regra 9 — Cadastro completo / incompleto

Campo `Campos Op Preenc Cli` (rótulo no Qlik: "Campos Op. Preenc. Cli.").

- **COMPLETO** — regex `CADASTR\w*\s+COMPLET` (CADASTRO/CADASTRADO/CADASTRADOS/CADASTROS +
  COMPLETO/COMPLETA) → seleciona a opção que reúne TODOS os campos:
  `CPF, Data Nasc, Gênero, Est Civil, CEP,  End, Nº End, Bairro, Cid, UF`
- **INCOMPLETO** — regex `CADASTR\w*\s+INCOMPLET` → seleciona a opção completa acima e
  aplica **SelectAlternative** (chave `Campos Op Preenc Cli_alternativa` no laço de
  filtros), invertendo para TODAS as outras opções = cadastros incompletos. Checado
  ANTES do COMPLETO (if/elif) para não cair no ramo errado.

> ⚠️ Texto **exato** lido do Qlik: contém `Gênero`, `Nº` (ordinal) e **espaço duplo** em
> `CEP,  End`. A seleção casa por qText exato (`selecionar_valores`), então o valor está
> hardcoded em `PREENC_CADASTRO_COMPLETO` / `CAMPO_PREENC_CLI` no motor. Aplicado pelo
> laço genérico de filtros (não precisa de tratamento especial).

---

## Pós-processamento (após extração)

Não vem do cluster, mas se aplica sempre:

- **Blacklist** — 5 telefones removidos de toda base:
  `92991224184`, `92988381128`, `92992648981`, `92985650349`, `92996090311`
- **Fixos por rede** — adicionados a toda base conforme `REDE`:
  - MANAUS: 11 números
  - BOA VISTA: 10 números
  - PORTO VELHO: 10 números
  - PÁTIO GOURMET: 13 números

---

## Notas finais

- Toda detecção opera sobre o texto em **MAIÚSCULAS** — o cluster pode estar em qualquer caixa.
- Acentos são tratados em ambas as formas (com e sem) na maioria das regras.
- Ordem de precedência importa: combinados sempre antes de individuais; bookmarks antes do fallback.
- Para adicionar novas regras: editar `interpretar_cluster()` em `talos_engine_api.py`.
- Para adicionar novas lojas: rodar `python talos_engine_api.py --lojas` e atualizar `LOJA_MAP`.
- Para adicionar novos bookmarks: criar/publicar no Qlik, pegar o ID via `--bookmarks`, adicionar em `BOOKMARKS_PRODUTO` e referenciar em `interpretar_cluster()`.
