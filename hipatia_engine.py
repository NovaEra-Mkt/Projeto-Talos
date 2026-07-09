#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
HIPÁTIA — Motor de Conversão pós-disparo
========================================

Segundo motor do Hermes (o primeiro é o TALOS, de extração/agendamento).
A Hipátia roda *no dia seguinte* da campanha e mede a conversão dos disparos:
cruza a Base Primária de vendas com as listas de telefones de cada campanha
(PUSH / SMS / WTP API) e grava as métricas no item correto do board
CALENDARIO PLANEJAMENTO CRM no Monday.com.

Origem: skill `crm-automation` (que Pedro rodava no Claude.ai). Aqui ela vira
uma ferramenta nativa do Hermes, reaproveitando a camada Monday do TALOS
(`talos_engine_api`): mesmo token, mesmo board, mesmo log.

REGRA CRÍTICA — filtro por data
-------------------------------
A Base Primária contém vendas de VÁRIOS dias. Cruzar a lista de uma campanha
contra a base inteira infla as métricas (chega a 4x). Para cada base secundária,
extraímos a data do disparo do NOME do arquivo (primeiros 10 caracteres,
`YYYY-MM-DD`) e filtramos a Base Primária por essa data ANTES de cruzar.

Fluxo
-----
1. Carrega a Base Primária (.xlsx) — pode ter múltiplas datas.
2. Para cada base secundária (.xlsx/.csv):
   - detecta canal e data pelo nome do arquivo;
   - WTP API → filtra status "Entregue"/"Lida", grava Universo Alcançado;
   - filtra a Base Primária pela data → cruza pelos telefones → calcula métricas;
   - acha o item no Monday (ID no nome do arquivo ⚡ ou Canal+Rede+Nome) e grava.
3. (Opcional) Base UA PUSH → grava o Universo Alcançado dos disparos PUSH.

Este módulo é SÍNCRONO (pandas + requests). O app o roda numa thread para não
travar a interface.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

import talos_engine_api as talos

log = talos.log  # mesmo logger → aparece no console do Hermes

# ─── Board / colunas (board CALENDARIO PLANEJAMENTO CRM) ───────────────────────
BOARD_ID = talos.BOARD_ID  # "8651864894"

# Colunas de MÉTRICA (numéricas) — destino da gravação
COL_UNIVERSO     = "numeric_mm0vs72c"   # Universo Alcançado (WTP API auto + PUSH via UA)
COL_CLIENTES     = "numeric_mm0yfhk5"   # Clientes que compraram
COL_FATURAMENTO  = "numeric_mm13jt12"   # R$ Faturamento
COL_CASHBACK     = "numeric_mm0yhxd5"   # C.B. Cedido
COL_ATENDIMENTOS = "numeric_mm13tetb"   # Atendimentos
# (Ticket Médio = formula_mm137s1n → calculado pelo próprio board)

# Colunas de IDENTIFICAÇÃO (para o fallback de busca sem ID no nome)
COL_CANAL = "color_mkx6wawt"
COL_REDE  = "color_mkx61qzs"
COL_REF   = "formula_mkx61fj4"   # REFERÊNCIA — só para desambiguar, NUNCA buscar por ela

# Índices dos status (status colors) no board
CANAL_INDICE = {"PUSH": 0, "SMS": 2, "WTP EMERCADO": 3, "WTP API": 4}
REDE_INDICE  = {"NE MAO": 0, "NE PVH": 2, "PÁTIO GOURMET": 3, "NE BV": 4}

# ─── Qlik: extração da BASE PRIMARIA (app/objeto mapeados em 2026-06) ───────────
# App "Aderência" — aba BASE PRIMARIA. O fluxo manual do Pedro é: selecionar a data,
# clicar "Selecionar Celulares" e exportar a tabela. Replicamos via Engine API:
# selecionar Data Mov → SelectAll no campo de celular → ler a tabela.
QLIK_BP_APP    = "94a7ff54-a24d-463c-9315-d5695e4d6720"
QLIK_BP_TABELA = "NaUw"                    # tabela: Data, Celular, Vlr Venda, Cashback, Atend.
QLIK_BP_CAMPO_DATA = "Data Mov"            # campo de data (mesmo do TALOS)
QLIK_BP_CAMPO_CEL  = "Celular Sem Mascara Cli"  # campo do botão "Selecionar Celulares" (selectAll)
QLIK_BP_COLUNAS = ["Data", "Celular", "Vlr Venda", "Vlr Cashback Venda", "Atendimentos"]

# Rede no nome do arquivo (UA usa "N - Nome da Rede") → rótulo do Monday
UA_REDE_MAP = {
    "2 - patio gourmet":       "PÁTIO GOURMET",
    "5 - nova era manaus":     "NE MAO",
    "7 - nova era boa vista":  "NE BV",
    "8 - nova era porto velho": "NE PVH",
}

# Sinônimos de rede que podem aparecer no NOME do arquivo da base secundária
REDE_SINONIMOS = {
    "NE MAO": ("NE MAO", "MANAUS", "MAO"),
    "NE PVH": ("NE PVH", "PORTO VELHO", "PVH"),
    "NE BV":  ("NE BV", "BOA VISTA", " BV"),
    "PÁTIO GOURMET": ("PATIO GOURMET", "PÁTIO GOURMET", "PATIO", "PÁTIO"),
}

# Inferência semântica para UA PUSH ambíguo: keyword na Mensagem → token no nome do item
UA_KEYWORDS = [
    (("tambaqui", "peixe", "peixaria"),               ("PEIXARIA",)),
    (("ração", "racao", "pet", "cachorro", "petshop"), ("PET",)),
    (("figurinha", "álbum", "album", "panini", "copa"), ("FIGURINHA", "ALBUM", "ÁLBUM", "COPA")),
    (("air fryer", "airfryer", "eletro", "tv ", "televis"), ("ELETRO", "AIR FRYER", "AIRFRYER")),
    (("café", "cafe", "dolce gusto", "juan valdez"),   ("CAFÉ", "CAFE")),
    (("corrida", "run", "pátio run", "patio run"),     ("CORRIDA", "RUN")),
    (("boteco", "heineken", "cerveja"),                ("BOTECO",)),
    (("massas", "mercato", "risoto"),                  ("MERCATO",)),
    (("pudim", "padaria", "lanchonete"),               ("PADARIA", "PUDIM")),
    (("churras", "picanha", "filé", "file"),           ("CHURRAS", "BRASA")),
]


# ─── Extração de metadados do nome do arquivo ──────────────────────────────────
def extrair_data_arquivo(nome: str):
    """Data do disparo = primeiros 10 caracteres do nome do arquivo (YYYY-MM-DD)."""
    base = Path(nome).name
    bruto = base[:10]
    try:
        return pd.to_datetime(bruto, format="%Y-%m-%d").date()
    except Exception:
        # fallback: procura YYYY-MM-DD em qualquer posição
        m = re.search(r"(\d{4}-\d{2}-\d{2})", base)
        if m:
            try:
                return pd.to_datetime(m.group(1)).date()
            except Exception:
                return None
        return None


def extrair_id_arquivo(nome: str):
    """ID do item Monday = número de 11+ dígitos no nome (ignora sufixos como _1_ / xlsx)."""
    base = Path(nome).stem  # sem extensão
    # prioriza a última "parte" (após o último separador), mas varre o nome todo
    m = re.search(r"(\d{11,})", base)
    return m.group(1) if m else None


def detectar_canal(nome: str) -> str:
    """Detecta o canal pelo nome do arquivo."""
    n = f" {Path(nome).name.upper()} "
    if "WTP API" in n or "WTP_API" in n or "WTPAPI" in n:
        return "WTP API"
    if "WTP EMERCADO" in n or "EMERCADO" in n:
        return "WTP EMERCADO"
    if "PUSH" in n:
        return "PUSH"
    if "SMS" in n:
        return "SMS"
    return ""


def detectar_rede(nome: str) -> str:
    """Detecta a rede (rótulo Monday) pelo nome do arquivo."""
    n = Path(nome).name.upper()
    for rotulo, sins in REDE_SINONIMOS.items():
        if any(s.upper() in n for s in sins):
            return rotulo
    return ""


def parse_nome_secundaria(nome: str) -> dict:
    """Quebra o nome do arquivo nas partes do board (Data, Canal, Rede, Nome, Cluster, ID)."""
    base = Path(nome).stem
    # separadores aceitos: ' - ' (atual) ou '_-_' (legado)
    if "_-_" in base:
        partes = [p.strip() for p in base.split("_-_")]
    else:
        partes = [p.strip() for p in base.split(" - ")]

    return {
        "arquivo":   Path(nome).name,
        "data":      extrair_data_arquivo(nome),
        "canal":     detectar_canal(nome),
        "rede":      detectar_rede(nome),
        "item_id":   extrair_id_arquivo(nome),
        # Nome do elemento e cluster: as partes do meio (quando houver), só p/ inferência/log
        "nome":      partes[3] if len(partes) >= 4 else (partes[-1] if partes else base),
        "cluster":   partes[4] if len(partes) >= 5 else "",
        "partes":    partes,
    }


# ─── Leitura das bases ─────────────────────────────────────────────────────────
def _achar_coluna(df: pd.DataFrame, *chaves: str):
    """Acha a 1ª coluna cujo nome contém alguma das chaves (case-insensitive)."""
    for chave in chaves:
        ck = chave.lower()
        for col in df.columns:
            if ck in str(col).lower():
                return col
    return None


def _ler_planilha(path: str) -> pd.DataFrame:
    """Lê .xlsx ou .csv num DataFrame, tentando separadores comuns para CSV."""
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xls"):
        return pd.read_excel(p)
    # CSV: tenta ; depois ,
    for sep in (";", ",", "\t"):
        try:
            df = pd.read_csv(p, sep=sep, dtype=str)
            if df.shape[1] > 1:
                return df
        except Exception:
            continue
    return pd.read_csv(p, dtype=str)


def _norm_tel(serie: pd.Series) -> pd.Series:
    """Normaliza telefones: só dígitos, como string.

    - Remove o sufixo '.0' ANTES do \\D: coluna numérica de .xlsx vira float e
      '5599...4567.0' ganharia um '0' extra no fim (cruzamento zera em silêncio).
    - Descarta vazios: '' casaria com as linhas sem celular da Base Primária,
      inflando clientes/faturamento.
    """
    s = (serie.dropna().astype(str)
              .str.replace(r"\.0+$", "", regex=True)
              .str.replace(r"\D", "", regex=True)
              .str.strip())
    return s[s != ""]


def preparar_base_de_df(df: pd.DataFrame, origem: str = "arquivo",
                        data_fixa=None) -> dict:
    """
    Prepara a Base Primária a partir de um DataFrame (de arquivo OU do Qlik):
    resolve os nomes das colunas (variam ligeiramente) e normaliza data/telefone/
    valores. Retorna {df, col_data, col_cel, col_venda, col_cashback, col_atend}.
    `data_fixa` (date) força a data de TODAS as linhas — usado no extrato do Qlik,
    onde já selecionamos uma única data e o texto vem como dd/mm/aaaa.
    """
    col_data     = _achar_coluna(df, "Data")
    col_cel      = _achar_coluna(df, "Celular", "Telefone", "Fone")
    col_venda    = _achar_coluna(df, "Vlr Venda", "Valor Venda", "Faturamento", "Venda")
    col_cashback = _achar_coluna(df, "Cashback")
    col_atend    = _achar_coluna(df, "Atendimento")

    faltando = [nome for nome, c in
                [("Data", col_data), ("Celular", col_cel), ("Vlr Venda", col_venda)]
                if c is None]
    if faltando:
        raise ValueError(
            f"Base Primária sem coluna(s) essencial(is): {', '.join(faltando)}. "
            f"Colunas encontradas: {list(df.columns)}")

    df = df.copy()
    if data_fixa is not None:
        df["_data_norm"] = data_fixa
    else:
        # dayfirst=True cobre dd/mm/aaaa (pt-BR) e não atrapalha ISO aaaa-mm-dd
        df["_data_norm"] = pd.to_datetime(df[col_data], errors="coerce",
                                          dayfirst=True).dt.date
    # celular: mesmo tratamento do _norm_tel ('.0' de float antes do \D)
    df["_cel_norm"]  = (df[col_cel].astype(str)
                        .str.replace(r"\.0+$", "", regex=True)
                        .str.replace(r"\D", "", regex=True).str.strip())
    # numéricos — cuidado com a origem:
    #   • coluna já numérica (.xlsx entrega float): NÃO tocar — remover '.' aqui
    #     transformava 123.45 em 12345 (100×).
    #   • texto COM vírgula (Qlik/CSV pt-BR '22.423,27'): '.' é milhar, ',' é decimal.
    #   • texto SEM vírgula: '.' é decimal — manter.
    for c in (col_venda, col_cashback, col_atend):
        if c is None or pd.api.types.is_numeric_dtype(df[c]):
            continue
        s = df[c].astype(str).str.replace(r"[^\d,.\-]", "", regex=True)
        tem_virgula = s.str.contains(",", regex=False)
        s = s.where(~tem_virgula,
                    s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
        df[c] = pd.to_numeric(s, errors="coerce")

    log.info("📗 Base Primária (%s): %d linhas · datas %s a %s",
             origem, len(df), df["_data_norm"].min(), df["_data_norm"].max())
    return {"df": df, "col_data": col_data, "col_cel": col_cel,
            "col_venda": col_venda, "col_cashback": col_cashback, "col_atend": col_atend}


def carregar_base_primaria(path: str) -> dict:
    """Lê a Base Primária de um arquivo (.xlsx/.csv) e a prepara."""
    return preparar_base_de_df(_ler_planilha(path), origem=Path(path).name)


# ─── Cruzamento + métricas ─────────────────────────────────────────────────────
def _cruzar(camp: pd.DataFrame, base: dict, canal: str, data_disparo, rotulo: str = "") -> dict:
    """
    Núcleo do cálculo: extrai telefones do disparo, filtra a Base Primária pela
    data e cruza. Compartilhado pelos fluxos manual (arquivo) e Monday (download).
    Retorna {erro, universo, clientes, faturamento, cashback, atendimentos}.
    """
    res = {"erro": None, "universo": None, "clientes": 0,
           "faturamento": 0.0, "cashback": 0.0, "atendimentos": 0}

    if data_disparo is None:
        res["erro"] = "data do disparo desconhecida"
        return res

    # ── telefones do disparo (regra especial para WTP API) ───────────────────
    if canal == "WTP API":
        col_tel = _achar_coluna(camp, "Contato/Telefone", "Contato", "Telefone", "Celular")
        col_st  = _achar_coluna(camp, "Status da mensagem", "Status")
        if col_tel is None:
            res["erro"] = "WTP API sem coluna de telefone (Contato/Telefone)"
            return res
        if col_st is None:
            # Sem 'Status da mensagem' o arquivo é a LISTA-ALVO do Qlik, não o
            # relatório de entrega — o universo sairia errado (alvo ≠ entregue).
            res["erro"] = ("WTP API sem coluna 'Status da mensagem' — anexe o "
                           "RELATÓRIO DE ENTREGA no item Monday (a lista-alvo não serve)")
            return res
        entregues = camp[col_st].astype(str).str.strip().str.lower()
        camp = camp[entregues.isin(["entregue", "lida"])]
        phones = set(_norm_tel(camp[col_tel]))
        res["universo"] = len(phones)   # Universo Alcançado = entregues/lidas únicos
    else:
        col_tel = _achar_coluna(camp, "Celular", "telefone", "Telefone", "Fone")
        if col_tel is None:
            res["erro"] = "base sem coluna de telefone (Celular)"
            return res
        phones = set(_norm_tel(camp[col_tel]))

    if not phones:
        res["erro"] = "nenhum telefone válido na base da campanha"
        return res

    # ── filtro CRÍTICO por data + cruzamento ─────────────────────────────────
    df = base["df"]
    df_dia = df[df["_data_norm"] == data_disparo]
    if df_dia.empty:
        # Sem vendas da data na base = gravaríamos ZEROS por cima do Monday como
        # se fosse conversão real. Erro explícito, nada gravado.
        res["erro"] = f"Base Primária não cobre a data {data_disparo} — nada gravado"
        return res
    matched = df_dia[df_dia["_cel_norm"].isin(phones)]

    res["clientes"] = int(matched["_cel_norm"].nunique())
    if base["col_venda"]:
        res["faturamento"] = float(matched[base["col_venda"]].sum(skipna=True) or 0.0)
    if base["col_cashback"]:
        res["cashback"] = float(matched[base["col_cashback"]].sum(skipna=True) or 0.0)
    if base["col_atend"]:
        res["atendimentos"] = int(matched[base["col_atend"]].sum(skipna=True) or 0)

    # Taxa de match — o alarme natural para bugs de normalização (DDI 55, '.0'
    # de float, formatos). Guardada no resultado (vai pro relatório consolidado).
    res["tel_lista"]  = len(phones)
    res["vendas_dia"] = int(len(df_dia))
    res["taxa_match"] = round(100.0 * res["clientes"] / len(phones), 2) if phones else 0.0
    log.info("   🔎 Match: %d tel na lista × %d vendas do dia → %d clientes (%.1f%%)",
             res["tel_lista"], res["vendas_dia"], res["clientes"], res["taxa_match"])
    if res["clientes"] == 0:
        log.warning("   ⚠️  0 matches — se inesperado, confira a normalização dos "
                    "telefones (DDI 55, zeros à esquerda) na lista e na Base Primária.")

    log.info("   📈 %s [%s/%s] · %d clientes · R$ %.2f · CB R$ %.2f · %d atend.%s",
             rotulo, canal, data_disparo,
             res["clientes"], res["faturamento"], res["cashback"], res["atendimentos"],
             f" · universo {res['universo']}" if res["universo"] is not None else "")
    return res


def processar_secundaria(path: str, base: dict, data_override=None) -> dict:
    """
    Fluxo MANUAL: processa UMA base secundária escolhida pelo usuário. Lê os
    metadados (data, canal, ID) do NOME do arquivo e calcula as métricas.
    """
    parsed = parse_nome_secundaria(path)
    canal  = parsed["canal"] or "?"
    data_disparo = data_override or parsed["data"]
    if data_disparo is None:
        return {**parsed, "data_usada": None, "universo": None, "clientes": 0,
                "faturamento": 0.0, "cashback": 0.0, "atendimentos": 0,
                "erro": "não consegui extrair a data do nome do arquivo"}
    camp = _ler_planilha(path)
    core = _cruzar(camp, base, canal, data_disparo, rotulo=parsed["arquivo"])
    return {**parsed, "data_usada": data_disparo, **core}


# ─── Localização do item no Monday ─────────────────────────────────────────────
_CACHE_ITENS = None  # cache do board (preenchido sob demanda no fallback)


def _carregar_itens_board() -> list:
    """Baixa (uma vez por execução) id/name/canal/rede de todos os itens do board."""
    global _CACHE_ITENS
    if _CACHE_ITENS is not None:
        return _CACHE_ITENS
    query = """
    query($boardId: ID!, $cursor: String) {
      boards(ids: [$boardId]) {
        items_page(limit: 500, cursor: $cursor) {
          cursor
          items { id name column_values(ids: ["%s","%s","%s"]) { id text } }
        }
      }
    }
    """ % (COL_CANAL, COL_REDE, COL_REF)
    itens, cursor = [], None
    while True:
        variables = {"boardId": BOARD_ID}
        if cursor:
            variables["cursor"] = cursor
        data = talos.monday_query(query, variables)
        if data.get("errors"):
            raise RuntimeError(f"Monday retornou erro na paginação: {data['errors']}")
        boards = (data.get("data") or {}).get("boards") or []
        page = boards[0].get("items_page", {}) if boards else {}
        for it in page.get("items", []):
            cols = {c["id"]: (c.get("text") or "") for c in it.get("column_values", [])}
            itens.append({"id": it["id"], "name": it.get("name", ""),
                          "canal": cols.get(COL_CANAL, ""), "rede": cols.get(COL_REDE, ""),
                          "ref": cols.get(COL_REF, "")})
        cursor = page.get("cursor")
        if not cursor or not page.get("items"):
            break
    _CACHE_ITENS = itens
    log.info("   Monday: %d itens carregados para busca por Canal+Rede+Nome", len(itens))
    return itens


def encontrar_item(parsed: dict) -> "str | None":
    """
    Acha o item do Monday. Passo 0: ID no nome do arquivo (zero chamadas).
    Fallback: Canal+Rede+Nome (busca em Python sobre o board inteiro).
    """
    if parsed.get("item_id"):
        return parsed["item_id"]

    canal, rede, nome = parsed.get("canal", ""), parsed.get("rede", ""), parsed.get("nome", "")
    itens = _carregar_itens_board()
    cand = [it for it in itens
            if (not canal or it["canal"].upper() == canal.upper())
            and (not rede or it["rede"].upper() == rede.upper())]
    if nome:
        nome_up = nome.upper()
        exatos = [it for it in cand if nome_up in (it["name"] or "").upper()]
        if len(exatos) == 1:
            return exatos[0]["id"]
        if len(exatos) > 1:
            log.warning("   ⚠️  %d itens batem Canal+Rede+Nome para '%s' — ambíguo, não gravo.",
                        len(exatos), nome)
        else:
            log.warning("   ⚠️  Nenhum item de %s/%s contém '%s' — não gravo em item de "
                        "nome divergente.", canal, rede, nome)
        return None   # com nome informado, NUNCA cair no 'único da rede/canal'
    if len(cand) == 1:
        return cand[0]["id"]
    log.warning("   ⚠️  Item não localizado no Monday (canal=%s rede=%s nome=%s).",
                canal, rede, nome)
    return None


# ─── Gravação no Monday ────────────────────────────────────────────────────────
def gravar_metricas(item_id: str, res: dict) -> bool:
    """Grava as métricas calculadas no item do Monday (uma só mutation)."""
    import json
    cols = {
        COL_CLIENTES:     str(res.get("clientes", 0)),
        COL_FATURAMENTO:  f"{res.get('faturamento', 0.0):.2f}",
        COL_CASHBACK:     f"{res.get('cashback', 0.0):.2f}",
        COL_ATENDIMENTOS: str(res.get("atendimentos", 0)),
    }
    if res.get("universo") is not None:   # WTP API
        cols[COL_UNIVERSO] = str(res["universo"])

    query = """
    mutation($board: ID!, $item: ID!, $vals: JSON!) {
      change_multiple_column_values(board_id:$board, item_id:$item, column_values:$vals) { id }
    }
    """
    try:
        r = talos.monday_query(query, {"board": BOARD_ID, "item": item_id,
                                       "vals": json.dumps(cols)})
        if r.get("errors"):
            log.error("   ❌ Monday recusou a gravação no item %s: %s", item_id, r["errors"])
            return False
        log.info("   ✅ Gravado no item %s: clientes=%s fat=R$%.2f cb=R$%.2f atend=%s%s",
                 item_id, cols[COL_CLIENTES], res.get("faturamento", 0.0),
                 res.get("cashback", 0.0), cols[COL_ATENDIMENTOS],
                 f" universo={res['universo']}" if res.get("universo") is not None else "")
        return True
    except Exception as e:
        log.error("   ❌ Falha ao gravar no item %s: %s", item_id, e)
        return False


def _gravar_universo(item_id: str, universo: int) -> bool:
    """Grava só o Universo Alcançado (usado no fluxo UA PUSH)."""
    import json
    query = """
    mutation($board: ID!, $item: ID!, $col: String!, $val: JSON!) {
      change_column_value(board_id:$board, item_id:$item, column_id:$col, value:$val) { id }
    }
    """
    try:
        r = talos.monday_query(query, {"board": BOARD_ID, "item": item_id,
                                       "col": COL_UNIVERSO, "val": json.dumps(str(universo))})
        if r.get("errors"):
            log.error("   ❌ Monday recusou o Universo no item %s: %s", item_id, r["errors"])
            return False
        return True
    except Exception as e:
        log.error("   ❌ Falha ao gravar Universo no item %s: %s", item_id, e)
        return False


# ─── Fluxo UA PUSH (Universo Alcançado dos disparos PUSH) ──────────────────────
def processar_ua_push(path: str, contexto: list) -> list:
    """
    Lê a base UA PUSH e grava o Universo Alcançado por campanha PUSH.
    `contexto` = lista dos itens já processados nesta execução
    (cada um: {item_id, rede, data, nome}). Resolve Rede+Data; em caso de
    ambiguidade tenta inferência semântica pela coluna Mensagem.
    """
    resultados = []
    ua = _ler_planilha(path)
    col_rede = _achar_coluna(ua, "Rede")
    col_data = _achar_coluna(ua, "Data Envio", "Data")
    col_msg  = _achar_coluna(ua, "Mensagem")
    col_push = _achar_coluna(ua, "Push")
    if not all([col_rede, col_data, col_push]):
        log.error("❌ Base UA PUSH sem colunas esperadas (Rede/Data Envio/Push).")
        return resultados

    ua = ua.copy()
    # dayfirst: "05/06/2026" é 5/jun (pt-BR), não 6/mai
    ua["_data"] = pd.to_datetime(ua[col_data], errors="coerce", dayfirst=True).dt.date
    ua["_rede"] = ua[col_rede].astype(str).str.strip().str.lower().map(UA_REDE_MAP)

    for _, row in ua.iterrows():
        rede, data_env = row["_rede"], row["_data"]
        raw = row[col_push]
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            push = pd.to_numeric(raw, errors="coerce")   # float de .xlsx: 1234.0 → 1234 (não 12340)
        else:
            push = pd.to_numeric(str(raw).replace(".", "").replace(",", ""),
                                 errors="coerce")
        msg = str(row[col_msg]) if col_msg else ""
        item = {"rede": rede, "data": str(data_env), "push": None if pd.isna(push) else int(push),
                "status": "", "item_id": None}

        cand = [c for c in contexto if c["rede"] == rede and str(c["data"]) == str(data_env)]
        if len(cand) == 1:
            item["item_id"] = cand[0]["item_id"]
        elif len(cand) > 1:
            escolhido = _inferir_por_mensagem(msg, cand)
            if escolhido:
                item["item_id"] = escolhido["item_id"]
            else:
                item["status"] = "ambíguo — informe manualmente"
                log.warning("   ⚠️  UA PUSH ambíguo (rede=%s data=%s): %d candidatos.",
                            rede, data_env, len(cand))
                resultados.append(item)
                continue
        else:
            item["status"] = "órfão — sem item correspondente nesta execução"
            log.warning("   ⚠️  UA PUSH órfão (rede=%s data=%s).", rede, data_env)
            resultados.append(item)
            continue

        if item["item_id"] and item["push"] is not None:
            ok = _gravar_universo(item["item_id"], item["push"])
            item["status"] = "gravado" if ok else "falha ao gravar"
            log.info("   ✅ UA PUSH item %s ← universo %s", item["item_id"], item["push"])
        resultados.append(item)
    return resultados


def _inferir_por_mensagem(msg: str, candidatos: list):
    """Tenta casar a Mensagem da UA com o nome do item via palavras-chave."""
    m = msg.lower()
    for gatilhos, tokens in UA_KEYWORDS:
        if any(g in m for g in gatilhos):
            bate = [c for c in candidatos
                    if any(t in (c.get("nome", "") or "").upper() for t in tokens)]
            if len(bate) == 1:
                return bate[0]
    return None


# ─── Qlik: extrair a BASE PRIMARIA por data ────────────────────────────────────
async def _ler_datas_qlik(cli) -> list:
    """Lê os valores do campo Data Mov via HyperCube de sessão (qWidth=1)."""
    defn = {"qProp": {"qInfo": {"qType": "HipatiaDatas"},
            "qHyperCubeDef": {
                "qDimensions": [{"qDef": {"qFieldDefs": [QLIK_BP_CAMPO_DATA]},
                                 "qNullSuppression": False}],
                "qMeasures": [],
                "qInitialDataFetch": [{"qLeft": 0, "qTop": 0, "qWidth": 1, "qHeight": 10000}]}}}
    r = await cli._call(cli._app_handle, "CreateSessionObject", defn)
    h = r.get("qReturn", {}).get("qHandle")
    layout = await cli._call(h, "GetLayout", {})
    pages = layout.get("qLayout", {}).get("qHyperCube", {}).get("qDataPages", [])
    valores = []
    for pg in pages:
        for row in pg.get("qMatrix", []):
            if row:
                valores.append({"qText": row[0].get("qText", ""), "qNum": row[0].get("qNum")})
    return valores


async def _ler_tabela_qlik(cli, obj_id: str) -> pd.DataFrame:
    """
    Lê uma tabela do Qlik com paginação adaptativa ao nº de colunas — o engine
    limita ~10.000 CÉLULAS por página (GetHyperCubeData código 6001 'too large').
    A tabela da BASE PRIMARIA tem 5 colunas, então o passo do Talos (5.000 linhas)
    estoura; aqui usamos ~9.000 células por página.
    """
    obj_r = await cli._call(cli._app_handle, "GetObject", {"qId": obj_id})
    obj_h = obj_r.get("qReturn", {}).get("qHandle")
    if not obj_h:
        return pd.DataFrame()
    layout = await cli._call(obj_h, "GetLayout", {})
    hc = layout.get("qLayout", {}).get("qHyperCube", {})
    n_rows = hc.get("qSize", {}).get("qcy", 0)
    n_cols = hc.get("qSize", {}).get("qcx", 1) or 1
    if n_rows == 0:
        return pd.DataFrame()
    page_h = max(1, 9000 // n_cols)     # mantém abaixo do limite de células
    linhas, offset = [], 0
    while offset < n_rows:
        altura = min(page_h, n_rows - offset)
        result = await cli._call(obj_h, "GetHyperCubeData", {
            "qPath": "/qHyperCubeDef",
            "qPages": [{"qLeft": 0, "qTop": offset, "qWidth": n_cols, "qHeight": altura}]})
        pages = result.get("qDataPages", [])
        rows = pages[0].get("qMatrix", []) if pages else []
        if not rows:
            break
        linhas.extend(rows)
        offset += len(rows)
        log.info("   📥 %d/%d linhas lidas...", offset, n_rows)
    data = [[c.get("qText", "") for c in row] for row in linhas]
    return pd.DataFrame(data)


async def _extrair_base_primaria_qlik(cookies: dict, data_alvo) -> pd.DataFrame:
    """
    Replica o fluxo manual no Qlik: seleciona a data, aplica o "Selecionar Celulares"
    (SelectAll no campo de celular) e lê a tabela. Retorna um DataFrame com as
    colunas QLIK_BP_COLUNAS. Levanta RuntimeError se a data não existir.
    """
    cli = talos.QlikEngineClient(cookies, app_id=QLIK_BP_APP)
    if not await cli.connect():
        raise RuntimeError("não consegui conectar ao Qlik (BASE PRIMARIA)")
    if not await cli.abrir_app():
        raise RuntimeError("não consegui abrir o app da BASE PRIMARIA no Qlik")
    try:
        await cli.limpar_selecoes()

        # 1) achar o qNum da data alvo
        valores = await _ler_datas_qlik(cli)
        alvo = None
        for v in valores:
            qn = v.get("qNum")
            if qn is None or qn != qn:
                continue
            dt = talos._qlik_serial_to_date(qn)
            if dt == data_alvo:
                alvo = v
                break
        if alvo is None:
            raise RuntimeError(
                f"a data {data_alvo:%d/%m/%Y} não existe na BASE PRIMARIA do Qlik "
                f"({len(valores)} datas disponíveis)")

        # 2) selecionar a data em Data Mov — VERIFICANDO o retorno: SelectValues
        # devolve {"qReturn": false} sem exceção quando falha; seguir adiante traria
        # a base com TODAS as datas e o data_fixa carimbaria tudo com a data do
        # disparo (inflação 4× silenciosa — exatamente a regra crítica).
        fr = await cli._call(cli._app_handle, "GetField", {"qFieldName": QLIK_BP_CAMPO_DATA})
        fh = fr.get("qReturn", {}).get("qHandle")
        if not fh:
            raise RuntimeError(f"campo '{QLIK_BP_CAMPO_DATA}' não encontrado no app da BASE PRIMARIA")
        sel = await cli._call(fh, "SelectValues", {
            "qFieldValues": [{"qText": alvo["qText"], "qIsNumeric": True,
                              "qNumber": alvo["qNum"]}],
            "qToggleMode": False, "qSoftLock": False})
        if not sel.get("qReturn", False):
            raise RuntimeError(f"seleção da data {alvo['qText']} falhou no Qlik — abortando")
        log.info("    📅 Data %s selecionada na BASE PRIMARIA.", alvo["qText"])

        # 3) replicar o botão "Selecionar Celulares" (SelectAll no campo de celular)
        fr2 = await cli._call(cli._app_handle, "GetField", {"qFieldName": QLIK_BP_CAMPO_CEL})
        fh2 = fr2.get("qReturn", {}).get("qHandle")
        if not fh2:
            raise RuntimeError(f"campo '{QLIK_BP_CAMPO_CEL}' não encontrado no app da BASE PRIMARIA")
        sa = await cli._call(fh2, "SelectAll", {"qSoftLock": False})
        if not sa.get("qReturn", False):
            raise RuntimeError("'Selecionar Celulares' (SelectAll) falhou no Qlik — abortando")
        log.info("    👥 'Selecionar Celulares' aplicado (SelectAll em %s).", QLIK_BP_CAMPO_CEL)

        # 4) ler a tabela (paginação adaptativa — 5 colunas)
        df = await _ler_tabela_qlik(cli, QLIK_BP_TABELA)
        if df.empty:
            raise RuntimeError("a tabela da BASE PRIMARIA voltou vazia para essa data")
        # nomear as colunas pela ordem conhecida da tabela
        if df.shape[1] == len(QLIK_BP_COLUNAS):
            df.columns = QLIK_BP_COLUNAS
        else:
            log.warning("⚠️  BASE PRIMARIA com %d colunas (esperava %d) — usando posições.",
                        df.shape[1], len(QLIK_BP_COLUNAS))
            df.columns = (QLIK_BP_COLUNAS + [f"col{i}" for i in range(df.shape[1])])[:df.shape[1]]
        return df
    finally:
        try:
            await cli.limpar_selecoes()
            await cli.desconectar()
        except Exception:
            pass


def extrair_base_primaria_qlik_sync(data_str: str) -> dict:
    """
    Wrapper síncrono: extrai a BASE PRIMARIA do Qlik pela data e devolve a base já
    preparada (mesmo formato de `carregar_base_primaria`). Cuida do loop asyncio
    (Playwright/CDP exige ProactorEventLoop no Windows) e do relogin do Qlik.
    """
    data_alvo = datetime.strptime(data_str, "%Y-%m-%d").date()

    async def _run(forcar_login):
        cookies = await talos.capturar_cookies_do_chrome(forcar_login=forcar_login)
        if not cookies:
            raise RuntimeError("sem cookies do Qlik — abra o Chrome (9222) e logue no Qlik")
        return await _extrair_base_primaria_qlik(cookies, data_alvo)

    try:
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except Exception:
        pass
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        try:
            df = loop.run_until_complete(_run(False))
        except talos.QlikSessionExpired:
            log.warning("🔑 Sessão Qlik expirada — relogando e tentando de novo...")
            df = loop.run_until_complete(_run(True))
    finally:
        try:
            loop.close()
        except Exception:
            pass
    return preparar_base_de_df(df, origem=f"Qlik {data_str}", data_fixa=data_alvo)


# ─── Fluxo MONDAY (download automático das listas por data) ────────────────────
def buscar_campanhas_enviadas(data_str: str, canais=("PUSH", "SMS", "WTP API")) -> list:
    """
    Lista as campanhas DISPARADAS (status ENVIADO) cuja Data do disparo == data_str
    (YYYY-MM-DD), filtrando pelos canais informados. Lê metadados das colunas do
    item (não do nome de arquivo). Retorna [{item_id, canal, rede, data, nome, ref}].
    """
    canais_up = {c.upper() for c in canais}
    query = """
    query($boardId: ID!, $cursor: String) {
      boards(ids: [$boardId]) {
        items_page(limit: 500, cursor: $cursor) {
          cursor
          items { id name column_values(ids: ["%s","%s","%s","%s","%s"]) { id text } }
        }
      }
    }
    """ % (talos.COL_STATUS, talos.COL_CANAL, talos.COL_REDE,
           talos.COL_DATA, talos.COL_REFERENCIA)

    itens, cursor = [], None
    while True:
        variables = {"boardId": BOARD_ID}
        if cursor:
            variables["cursor"] = cursor
        data = talos.monday_query(query, variables)
        if data.get("errors"):
            raise RuntimeError(f"Monday retornou erro na paginação: {data['errors']}")
        boards = (data.get("data") or {}).get("boards") or []
        page = boards[0].get("items_page", {}) if boards else {}
        for it in page.get("items", []):
            cols = {c["id"]: (c.get("text") or "") for c in it.get("column_values", [])}
            status = cols.get(talos.COL_STATUS, "")
            data_item = (cols.get(talos.COL_DATA, "") or "")[:10]
            canal = cols.get(talos.COL_CANAL, "")
            # igualdade (não substring): "NÃO ENVIADO"/"REENVIADO" não podem casar
            if (status or "").strip().upper() != talos.STATUS_ENVIADO.upper():
                continue
            if data_item != data_str:
                continue
            if canal.upper() not in canais_up:
                continue
            itens.append({"item_id": it["id"], "nome": it.get("name", ""),
                          "canal": canal, "rede": cols.get(talos.COL_REDE, ""),
                          "data": data_item, "ref": cols.get(talos.COL_REFERENCIA, "")})
        cursor = page.get("cursor")
        if not cursor or not page.get("items"):
            break

    log.info("📅 Monday: %d campanha(s) ENVIADO em %s (canais %s).",
             len(itens), data_str, "/".join(canais))
    return itens


def baixar_lista_campanha(item_id: str, canal: str = ""):
    """Baixa o anexo mais recente do item (coluna Arquivos). Para WTP API aceita
    também .xlsx — o relatório de entrega costuma vir em Excel."""
    if (canal or "").upper() == "WTP API":
        return talos.monday_baixar_arquivo_campanha(item_id, extensoes=(".csv", ".xlsx", ".xls"))
    return talos.monday_baixar_arquivo_campanha(item_id)


def processar_campanha_monday(item: dict, base: dict, path) -> dict:
    """
    Fluxo MONDAY: processa UMA campanha já baixada. Metadados vêm do item Monday;
    a data do disparo vem da coluna Data.
    """
    try:
        data_disparo = pd.to_datetime(item.get("data"), errors="coerce").date()
    except Exception:
        data_disparo = None
    res = {"arquivo": Path(path).name if path else "(sem arquivo)",
           "item_id": item["item_id"], "item_id_final": item["item_id"],
           "canal": item.get("canal", "?"), "rede": item.get("rede", ""),
           "nome": item.get("nome", ""), "data_usada": data_disparo,
           "universo": None, "clientes": 0, "faturamento": 0.0,
           "cashback": 0.0, "atendimentos": 0, "erro": None}
    camp = _ler_planilha(path)
    core = _cruzar(camp, base, res["canal"], data_disparo,
                   rotulo=f"{item.get('ref') or item.get('nome')} ({item['item_id']})")
    res.update(core)
    return res


def rodar_conversao_monday(base_primaria, data_str: str,
                           canais=("PUSH", "SMS", "WTP API"),
                           ua_push_path: "str | None" = None) -> dict:
    """
    Orquestra a conversão BAIXANDO as listas do Monday: encontra as campanhas
    ENVIADO da data, baixa a lista anexada de cada uma, cruza com a Base Primária
    e grava as métricas. Retorna o mesmo formato de `rodar_conversao`.
    `base_primaria` pode ser uma base já preparada (dict) ou um caminho de arquivo.
    WTP API: exige o RELATÓRIO DE ENTREGA anexado no item (coluna 'Status da
    mensagem'). `ua_push_path` (opcional): base UA PUSH — grava o Universo.
    """
    log.info("🧮 Hipátia (Monday) — conversão das campanhas de %s.", data_str)
    base = base_primaria if isinstance(base_primaria, dict) else carregar_base_primaria(base_primaria)
    itens = buscar_campanhas_enviadas(data_str, canais)

    resultados, contexto = [], []
    gravados = falhas = 0
    for item in itens:
        ref = item.get("ref") or item.get("nome") or item["item_id"]
        try:
            path = baixar_lista_campanha(item["item_id"], canal=item.get("canal", ""))
        except Exception as e:
            path = None
            log.error("❌ Erro ao baixar lista do item %s: %s", item["item_id"], e)
        if not path:
            resultados.append({"arquivo": f"{ref}", "item_id": item["item_id"],
                               "item_id_final": item["item_id"], "canal": item.get("canal", "?"),
                               "rede": item.get("rede", ""), "nome": item.get("nome", ""),
                               "data_usada": item.get("data"), "gravado": False,
                               "erro": "nenhuma lista anexada no item Monday"})
            falhas += 1
            continue

        try:
            res = processar_campanha_monday(item, base, path)
        except Exception as e:
            res = {"arquivo": Path(path).name, "item_id": item["item_id"],
                   "item_id_final": item["item_id"], "canal": item.get("canal", "?"),
                   "erro": str(e)}
            log.error("❌ Erro ao processar item %s: %s", item["item_id"], e)

        if res.get("erro"):
            res["gravado"] = False
            falhas += 1
            resultados.append(res)
            continue

        if gravar_metricas(item["item_id"], res):
            res["gravado"] = True
            gravados += 1
            contexto.append({"item_id": item["item_id"], "rede": item.get("rede"),
                             "data": str(res.get("data_usada")), "nome": item.get("nome", "")})
        else:
            res["gravado"] = False
            falhas += 1
        resultados.append(res)

    # UA PUSH (opcional) — mesmo fluxo do modo manual, com o contexto desta execução
    ua_res = []
    if ua_push_path:
        log.info("🛰️  Processando base UA PUSH (Universo Alcançado).")
        ua_res = processar_ua_push(ua_push_path, contexto)

    log.info("🧮 Hipátia (Monday) — concluído: %d gravado(s), %d falha(s)%s.",
             gravados, falhas, f", {len(ua_res)} linha(s) UA" if ua_res else "")
    return {"resultados": resultados, "ua": ua_res, "gravados": gravados, "falhas": falhas}


def rodar_conversao_periodo(data_ini: str, data_fim: str, base_arquivo=None,
                            canais=("PUSH", "SMS", "WTP API")) -> dict:
    """
    Roda a conversão para um INTERVALO de datas [data_ini, data_fim] (inclusive).
    Para CADA dia: usa a Base Primária daquele dia (extraída do Qlik, ou filtrada
    do arquivo informado) e processa as campanhas ENVIADO daquele dia. Consolida.
    `base_arquivo`: caminho de um .xlsx/.csv que cobre o período (opcional). Se None,
    a base de cada dia é extraída do Qlik. As campanhas são casadas pela data do
    disparo (regra crítica preservada — `_cruzar` filtra a base pela data).
    """
    d0 = datetime.strptime(data_ini, "%Y-%m-%d").date()
    d1 = datetime.strptime(data_fim, "%Y-%m-%d").date()
    if d1 < d0:
        d0, d1 = d1, d0
    dias, d = [], d0
    while d <= d1:
        dias.append(d.isoformat())
        d += timedelta(days=1)

    log.info("🗓️  Hipátia — período %s a %s (%d dia(s)).", d0, d1, len(dias))
    # Arquivo: carrega UMA vez (cobre vários dias). Qlik: extrai por dia (no laço).
    base_fix = carregar_base_primaria(base_arquivo) if base_arquivo else None

    resultados, ua = [], []
    gravados = falhas = 0
    for D in dias:
        log.info("── Dia %s ──────────────────────────────", D)
        try:
            base = base_fix if base_fix is not None else extrair_base_primaria_qlik_sync(D)
        except Exception as e:
            log.error("❌ [%s] Base Primária indisponível: %s — pulando o dia.", D, e)
            continue
        saida = rodar_conversao_monday(base, D, canais=canais)
        resultados += saida["resultados"]
        ua += saida["ua"]
        gravados += saida["gravados"]
        falhas += saida["falhas"]

    log.info("🗓️  Hipátia — período concluído: %d gravado(s), %d falha(s) em %d dia(s).",
             gravados, falhas, len(dias))
    return {"resultados": resultados, "ua": ua, "gravados": gravados, "falhas": falhas}


# ─── Orquestrador (fluxo manual por arquivos) ──────────────────────────────────
def rodar_conversao(base_primaria_path: str, secundarias_paths: list,
                    ua_push_path: str | None = None,
                    datas_override: dict | None = None) -> dict:
    """
    Executa a conversão completa. `datas_override` = {arquivo: date} para
    exceções (usar a lista de um dia contra outra data).
    Retorna {resultados: [...], ua: [...], gravados: n, falhas: n}.
    """
    global _CACHE_ITENS
    _CACHE_ITENS = None  # zera o cache de itens a cada execução

    datas_override = datas_override or {}
    log.info("🧮 Hipátia — iniciando conversão de %d base(s) secundária(s).",
             len(secundarias_paths))
    base = carregar_base_primaria(base_primaria_path)

    resultados, contexto = [], []
    gravados = falhas = 0

    for path in secundarias_paths:
        nome = Path(path).name
        try:
            res = processar_secundaria(path, base,
                                       data_override=datas_override.get(nome))
        except Exception as e:
            res = {"arquivo": nome, "erro": str(e), "canal": detectar_canal(nome)}
            log.error("❌ Erro ao processar %s: %s", nome, e)

        if res.get("erro"):
            res["item_id_final"] = None
            res["gravado"] = False
            falhas += 1
            resultados.append(res)
            continue

        item_id = encontrar_item(res)
        res["item_id_final"] = item_id
        if item_id and gravar_metricas(item_id, res):
            res["gravado"] = True
            gravados += 1
            contexto.append({"item_id": item_id, "rede": res.get("rede"),
                             "data": str(res.get("data_usada")), "nome": res.get("nome", "")})
        else:
            res["gravado"] = False
            falhas += 1
        resultados.append(res)

    ua_res = []
    if ua_push_path:
        log.info("🛰️  Processando base UA PUSH (Universo Alcançado).")
        ua_res = processar_ua_push(ua_push_path, contexto)

    log.info("🧮 Hipátia — concluído: %d gravado(s), %d falha(s)%s.",
             gravados, falhas,
             f", {len(ua_res)} linha(s) UA" if ua_res else "")
    return {"resultados": resultados, "ua": ua_res, "gravados": gravados, "falhas": falhas}


# ─── CLI rápido (debug) ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Hipátia — motor de conversão (CLI de teste)")
    ap.add_argument("--primaria", required=True, help="Base Primária (.xlsx)")
    ap.add_argument("--secundaria", nargs="+", required=True, help="Bases secundárias")
    ap.add_argument("--ua", help="Base UA PUSH (opcional)")
    ap.add_argument("--token", help="Monday API token (ou env MONDAY_API_TOKEN)")
    args = ap.parse_args()
    if args.token:
        talos.MONDAY_API_TOKEN = args.token
    rodar_conversao(args.primaria, args.secundaria, args.ua)
