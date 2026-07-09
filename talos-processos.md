# TALOS — Processos Confirmados e Validados

> Última atualização: 2026-04-15
> Todos os processos abaixo foram testados e validados em produção.

---

## 1. Filtro de Data — `selecionar_por_data_mov()`

### Por que existe este processo

O campo aparente `Mes Ano Mov` (exibido como "Mês Ano" no UI do Qlik) é uma **expressão
do Master Calendar**, não um field bruto. `GetField("Mes Ano Mov")` retorna erro.

Diagnóstico `--test-date-filter` (2026-04-15) revelou:

| Campo | Efeito em BASE DE NÚMEROS | Motivo |
|-------|--------------------------|--------|
| `Mes Mov` | ❌ Nenhum (Δ = 0) | Campo derivado sem ligação direta |
| `Ano Mov` | ✅ Filtra (1.4M → 541K) | Campo direto em VENDA_CABEC |
| `Data Mov` | ✅ Filtra por mês/ano (1.4M → 541K) | Campo raiz em VENDA_CABEC |

### Como funciona

```python
# Em processar_campanha, quando campo == "Mes Ano Mov":
ok = await cliente.selecionar_por_data_mov(valores)
# valores = ['jan 2026', 'fev 2026', 'mar 2026', 'abr 2026']
```

Internamente `selecionar_por_data_mov`:
1. Parseia `['jan 2026', 'fev 2026', ...]` em set de `(ano, mes_num)` usando `MESES_PT`
2. Chama `_debug_campo_valores("Data Mov", n_linhas=1300)` para ler todas as datas via HyperCube de sessão
3. Converte o `qNum` (serial Qlik = dias desde 30/12/1899) para `date` Python via `_qlik_serial_to_date()`
4. Filtra as datas cujo `(year, month)` está no set alvo
5. Chama `GetField("Data Mov") + SelectValues(qFieldValues=[...])` com os qNums filtrados

### Cascata de fallback

```
Tentativa 1: selecionar_por_data_mov()       ← principal (funciona)
Tentativa 2: selecionar_via_filterpane()     ← reservada (não funciona atualmente)
Tentativa 3: selecionar_por_ano_mes()        ← legado (sem filtro de mês, só ano)
```

### Resultado validado

```
Antes (sem Data Mov): 6.607 registros — sem filtro de mês
Depois (com Data Mov): 5.093 registros — jan-abr 2026, Boa Vista, GRANBON
Pedro confirmou manualmente: resultado correto ✅
```

### Regra da primeira quinzena

Se hoje é dia 1–15, o mês corrente está incompleto → lookback de N meses inclui +1 mês.
Função `meses_para_selecionar(n_meses)` aplica esta regra automaticamente.
Nunca retorna meses futuros.

---

## 2. Filtro Cliente Cadastrado — `selecionar_valores()`

### Como funciona

Campo `Cliente Cadastrado` na tabela CLIENTE. Aceita `GetField + SelectValues` normalmente.

```python
# Em interpretar_cluster:
if "CLIENTES CADASTRADOS" in cluster:
    filtros["Cliente Cadastrado"] = ["Sim"]
elif "CLIENTES IDENTIFICADOS" in cluster:
    filtros["Cliente Cadastrado"] = ["Sim", "Não"]

# Em processar_campanha (via selecionar_valores):
await cliente.selecionar_valores("Cliente Cadastrado", ["Sim"])
```

Internamente `selecionar_valores`:
1. `GetField("Cliente Cadastrado")` → handle
2. `SelectValues(qFieldValues=[{"qText": "Sim", "qIsNumeric": False}])` → True
3. Retry automático (até 3 tentativas, espera de 5s) em caso de timeout

### Resultado validado

Sempre funciona — campo direto, associação simples, sem surpresas.

---

## 3. Filtro Produto GRANBON — `selecionar_wildcard()`

### Como funciona

Campo `Produto` na tabela PARCEIRO_PRODUTO. Usa `Select(qMatch)` com wildcard.

```python
# Em interpretar_cluster:
if "GRANBON" in cluster and "NÃO COMPRARAM" not in cluster:
    filtros["_wildcard_Produto"] = ["*GRANBON*"]
elif "NÃO COMPRARAM GRANBON" in cluster:
    filtros["_wildcard_Produto"] = ["*GRANBON*"]
    filtros["Produto_alternativa"] = ["*GRANBON*"]  # SelectAlternativa

# Em processar_campanha (via selecionar_wildcard):
await cliente.selecionar_wildcard("Produto", "*GRANBON*")
```

Internamente `selecionar_wildcard`:
1. `GetField("Produto")` → handle
2. `Select(qMatch="*GRANBON*", qSoftLock=False)` → True
3. Para `NÃO COMPRARAM GRANBON`: após Select, chama `selecionar_alternativa("Produto")`
   que executa `SelectAlternative` — captura quem NÃO comprou GRANBON

### Por que wildcard e não SelectValues

O campo `Produto` contém nomes completos como "GRANBON MERCEARIA", "GRANBON TRADICIONAL", etc.
Tentar selecionar o texto exato falharia. O wildcard `*GRANBON*` captura todos os produtos
da linha com um único comando.

### Resultado validado

`*GRANBON*` aplicado em 'Produto' → ✅ (6607 → filtro funcionando)
`NÃO COMPRARAM GRANBON` → wildcard + SelectAlternativa → testado e validado.

---

## Comandos de diagnóstico disponíveis

```bash
# Verificar se filtros de data propagam para BASE
python talos_engine_api.py --test-date-filter

# Ver estrutura completa de todos os objetos do Qlik
python talos_engine_api.py --dump

# Listar campos do modelo de dados
python talos_engine_api.py --campos

# Testar conectividade
python talos_engine_api.py --ping
```

---

## Referência: Fluxo completo de uma campanha

```
Monday (PLANEJADO CRM)
  → interpretar_cluster(base_cluster, rede, canal)
  → filtros = {
      "Cliente Cadastrado": ["Sim"],          # Regra 1
      "Mes Ano Mov": ["jan 2026", ...],       # Regra 2 → vira Data Mov internamente
      "Rede Preferida": ["7 - Nova Era BV"],  # Regra 3
      "_wildcard_Produto": ["*GRANBON*"],     # Regra 4
    }
  → processar_campanha():
      ClearAll
      selecionar_valores("Cliente Cadastrado", ["Sim"])
      selecionar_por_data_mov(["jan 2026", ...])     ← DATA MOV ← CRÍTICO
      selecionar_valores("Rede Preferida", [...])
      selecionar_wildcard("Produto", "*GRANBON*")
      _contar_base() → volume check → Alto Grau se necessário
      ler_base_de_numeros() → DataFrame
      enriquecer com fixos + deduplicar
      salvar CSV
      Monday: upload + volume + status BASE ANALISADA
```
