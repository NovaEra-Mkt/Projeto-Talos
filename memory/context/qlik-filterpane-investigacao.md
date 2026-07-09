# Qlik Engine API — Investigação Filterpane (Arquivo Morto)

> Documento de arqueologia técnica. Registra tudo que foi tentado e falhou para
> nunca repetir os mesmos caminhos. Atualizado em: 2026-04-15.

---

## Contexto

O filterpane `PDYXB` na sheet `bf453004` tem 18 filhos listbox. O objetivo era
usar `SelectListObjectValues` com `qElemNumbers` para selecionar meses — exatamente
como o Qlik UI faz internamente ao clicar num filtro.

## IDs dos listboxes filhos (dump 2026-04-14)

| Listbox (UI) | Campo | ID | Qtd valores |
|---|---|---|---|
| Mês Ano | `Mes Ano Mov` (expressão) | `081ad105-ea15-41c9-bb0a-7fa7d0677fb0` | 40 |
| Ano | `Ano Mov` | `924cb045-254b-448f-8f84-32a33d027760` | 4 |
| Mês | `Mes Mov` | `0ace23ea-234a-481d-b40c-64e8de697c57` | 12 |
| Data | `Data Mov` | `2dfb0d56-0980-4412-a15e-48e2cfd9d2a8` | 1188 |

## O que foi tentado e falhou

### Tentativa 1 — GetField("Mes Ano Mov") + SelectValues
`Mes Ano Mov` é expressão do Master Calendar — não existe como field bruto.
`GetField` retorna erro. Descartado.

### Tentativa 2 — GetField("Ano Mov"/"Mes Mov") + SelectValues
`Ano Mov` → retorna True mas `Mes Mov` NÃO propaga para BASE DE NÚMEROS.
Diagnóstico confirmado via `--test-date-filter`:
- `Ano Mov = 2026` → BASE: 1.4M → 541K ✅
- `Mes Mov = jan-abr` → BASE: 1.4M → 1.4M ❌ (ZERO efeito)

### Tentativa 3 — GetListObjectData no filho (direto)
`GetObject(child_id)` + `GetListObjectData(qPath="/qListObjectDef")` →
**"Sub object path not found"**
Causa: filhos de filterpane não têm `qListObjectDef` em seu próprio property tree.
A definição vive dentro do filterpane pai (qChildListDef).

### Tentativa 4 — GetListObjectData no pai (PDYXB) com paths variados

`GetProperties(PDYXB)` revelou: `qChildListDef = {"qData": {...}}` (só schema, sem filhos indexados)

8 paths tentados, todos retornaram "Sub object path not found":
```
/qUndoExclude/qChildListDef/items/{i}/data/qListObjectDef
/qUndoExclude/qChildListDef/items/{i}/qListObjectDef
/qUndoExclude/items/{i}/qListObjectDef
/qChildListDef/items/{i}/qListObjectDef
/qChildListDef/{i}/qListObjectDef
/qUndoExclude/qChildListDef/{i}/qListObjectDef
/qUndoExclude/children/{i}/qListObjectDef
```

### Tentativa 5 — GetLayout → qChildList.qItems[i].qData
Cada filho no layout tem keys `['qInfo', 'qMeta', 'qData']`.
`qData` contém dados extraídos via o schema `qChildListDef.qData`.
Não expõe `qListObjectDef` diretamente — conteúdo exato não mapeado.

## Conclusão técnica

Em esta versão do Qlik Sense / Engine API:
- Filhos de filterpane são "static children" — suas definições vivem no pai
- `GetListObjectData` no filho falha sempre (path não existe)
- `GetListObjectData` no pai com path para filho falha sempre (schema sem index)
- A solução de contorno foi usar `Data Mov` (campo raiz) via GetField+SelectValues

## Solução adotada

Ver `memory/projects/talos-processos.md` — seção "Filtro de Data".
Método `selecionar_por_data_mov()` em `talos_engine_api.py`.
