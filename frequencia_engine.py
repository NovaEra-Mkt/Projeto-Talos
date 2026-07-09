#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FREQUÊNCIA DE DISPAROS — Fases 1-3 (monitoramento de saturação por celular)
============================================================================

Registra, num banco local SQLite, TODO disparo que passa pelo extrator do Talos:
para cada celular da base extraída grava (celular, canal, campanha, data, hora).
A partir desse log dá para contar quantos disparos cada celular recebeu numa
janela (ex.: 7 dias), somando canais e campanhas.

Fase 1 — log + contador (`registrar_disparo`, `frequencia`, `frequencia_de`).
Fase 2 — alerta de excesso pré-envio + painel (`cruzar_base`, `distribuicao`,
`top_frequencia`, `mascarar_celular`).
Fase 3 — custo acoplado à frequência (`custo_por_canal`, `custo_total`,
`custo_excedente`) — quantifica o gasto em disparo duplicado/baixa prioridade.

Cobertura: reflete o que é EXTRAÍDO pelo Hermes (PUSH/SMS via Talos; WhatsApp/WTP
só se a base for extraída aqui). Disparos feitos fora do Hermes não entram.

Independente do talos_engine_api (evita import circular) — usa o mesmo logger.
Escrita segura em thread (o Talos roda em thread própria): 1 conexão por operação.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("talos")

DB_PATH = Path(__file__).parent / "frequencia.db"
LIMITE_SEMANAL = 3          # limite de referência de disparos/semana por celular
RETENCAO_DIAS  = 90         # expurgo: mantém os últimos N dias

# Custo unitário por canal (Fase 3 — argumento financeiro da proposta).
# SMS: R$0,12 via eMercado. WhatsApp: R$0,60 via Invio (canal gravado como
# "WTP API"/"WTP EMERCADO"). PUSH: sem custo unitário rastreado (CMS Zeuss).
CUSTO_CANAL = {"SMS": 0.12, "WTP API": 0.60, "WTP EMERCADO": 0.60, "PUSH": 0.0}


def _so_digitos(x) -> str:
    return "".join(ch for ch in str(x) if ch.isdigit())


def _conn():
    c = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        c.execute("PRAGMA journal_mode=WAL")   # concorrência leitura/escrita
    except Exception:
        pass
    return c


def _init():
    with closing(_conn()) as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS disparos (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                celular       TEXT NOT NULL,
                canal         TEXT,
                campanha_id   TEXT,
                referencia    TEXT,
                data          TEXT,   -- data do disparo (AAAA-MM-DD)
                hora          TEXT,
                registrado_em TEXT    -- quando a linha foi gravada
            )""")
        c.execute("CREATE INDEX IF NOT EXISTS ix_cel_data ON disparos(celular, data)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_data     ON disparos(data)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_camp      ON disparos(campanha_id)")
        # evita duplicar o MESMO celular na MESMA campanha (reprocesso da base)
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_cel_camp ON disparos(celular, campanha_id)")
        c.commit()


def registrar_disparo(celulares, canal: str, campanha_id, referencia: str,
                      data: str = "", hora: str = "") -> int:
    """Grava 1 linha por celular da base. Idempotente por (celular, campanha):
    reprocessar a mesma campanha não duplica. Retorna quantos foram gravados."""
    norm = {d for d in (_so_digitos(x) for x in celulares) if d}
    if not norm:
        return 0
    data = (data or date.today().isoformat())[:10]
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cid = str(campanha_id or "")
    _init()
    try:
        with closing(_conn()) as c:
            cur = c.executemany(
                "INSERT OR IGNORE INTO disparos"
                "(celular,canal,campanha_id,referencia,data,hora,registrado_em)"
                " VALUES(?,?,?,?,?,?,?)",
                [(cel, canal, cid, referencia, data, hora, ts) for cel in norm])
            gravados = cur.rowcount
            c.commit()
        log.info("📊 Frequência: %d celular(es) registrado(s) no log (%s · %s).",
                 gravados, canal or "?", data)
        return gravados
    except Exception as e:
        log.warning("⚠️  Frequência: falha ao gravar o log — %s", e)
        return 0


# ─── Consultas (para as próximas fases: contador, painel, alerta, custo) ─────
def _corte(dias: int) -> str:
    return (date.today() - timedelta(days=dias)).isoformat()


def frequencia(dias: int = 7) -> dict:
    """{celular: nº de disparos} nos últimos `dias` (soma canais/campanhas)."""
    _init()
    with closing(_conn()) as c:
        rows = c.execute(
            "SELECT celular, COUNT(*) FROM disparos WHERE data >= ? GROUP BY celular",
            (_corte(dias),)).fetchall()
    return {cel: n for cel, n in rows}


def frequencia_de(celular, dias: int = 7) -> int:
    """Quantos disparos um celular recebeu nos últimos `dias`."""
    _init()
    with closing(_conn()) as c:
        return c.execute("SELECT COUNT(*) FROM disparos WHERE celular=? AND data>=?",
                         (_so_digitos(celular), _corte(dias))).fetchone()[0]


def mascarar_celular(celular) -> str:
    """Mascara o meio do número para exibição no painel (privacidade): 92999•••01."""
    d = _so_digitos(celular)
    if len(d) <= 6:
        return d
    return f"{d[:4]}•••{d[-2:]}"


def top_frequencia(dias: int = 7, limite: int = LIMITE_SEMANAL, top: int = 50) -> list:
    """Os `top` celulares com mais disparos na janela, já mascarados p/ o painel.
    [{celular_mascarado, n, saturado}], ordenado por n desc."""
    freq = frequencia(dias)
    ordenado = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    return [{"celular_mascarado": mascarar_celular(cel), "n": n, "saturado": n >= limite}
            for cel, n in ordenado]


def distribuicao(dias: int = 7, limite: int = LIMITE_SEMANAL) -> dict:
    """Distribuição por faixa de disparos na janela + nº de saturados."""
    freq = frequencia(dias)
    faixas = {"1": 0, "2": 0, "3+": 0}
    for n in freq.values():
        faixas["1" if n == 1 else "2" if n == 2 else "3+"] += 1
    return {"faixas": faixas, "total_celulares": len(freq),
            "saturados": sum(1 for n in freq.values() if n >= limite),
            "limite": limite, "dias": dias}


def cruzar_base(celulares, limite: int = LIMITE_SEMANAL, dias: int = 7) -> dict:
    """Dada uma base nova, diz quantos celulares JÁ atingiram o limite na janela
    (para o alerta de excesso — fase 2, avaliado ANTES do envio)."""
    freq = frequencia(dias)
    norm = {d for d in (_so_digitos(x) for x in celulares) if d}
    saturados = sorted(cel for cel in norm if freq.get(cel, 0) >= limite)
    return {"total": len(norm), "n_saturados": len(saturados),
            "saturados": saturados, "limite": limite, "dias": dias}


# ─── Custo acoplado à frequência (Fase 3) ──────────────────────────────────────
def custo_unitario(canal: str) -> float:
    """Custo de UMA mensagem no canal informado (R$). Casa por nome exato primeiro
    (CUSTO_CANAL); senão por substring (cobre variações de rótulo do canal)."""
    c = (canal or "").strip().upper()
    if c in CUSTO_CANAL:
        return CUSTO_CANAL[c]
    if "WTP" in c or "WHATSAPP" in c:
        return CUSTO_CANAL["WTP API"]
    if "SMS" in c:
        return CUSTO_CANAL["SMS"]
    return 0.0


def custo_por_canal(dias: "int | None" = None) -> dict:
    """{canal: {disparos, custo}} — todo o log, ou só os últimos `dias` dias."""
    _init()
    q = "SELECT canal, COUNT(*) FROM disparos"
    params: tuple = ()
    if dias:
        q += " WHERE data >= ?"
        params = (_corte(dias),)
    q += " GROUP BY canal"
    with closing(_conn()) as c:
        rows = c.execute(q, params).fetchall()
    out = {}
    for canal, n in rows:
        canal = canal or "(sem canal)"
        out[canal] = {"disparos": n, "custo": round(n * custo_unitario(canal), 2)}
    return out


def custo_total(dias: "int | None" = None) -> dict:
    """Custo total do log (ou da janela de `dias`), somando todos os canais."""
    por_canal = custo_por_canal(dias)
    return {"disparos": sum(v["disparos"] for v in por_canal.values()),
            "custo": round(sum(v["custo"] for v in por_canal.values()), 2),
            "por_canal": por_canal, "dias": dias}


def custo_excedente(dias: int = 7, limite: int = LIMITE_SEMANAL) -> dict:
    """
    Estima o custo dos disparos EXCEDENTES: para cada celular, os disparos que
    ultrapassam o limite semanal (a partir do (limite+1)-ésimo, na ordem em que
    foram registrados dentro da janela). É o "gasto em disparo duplicado/baixa
    prioridade" citado na proposta — argumento financeiro para a atualização.
    Aproximação: quando há empate de data/hora, a ordem de registro (id) decide
    qual conta como excedente — suficiente para estimativa, não para conciliação.
    """
    _init()
    with closing(_conn()) as c:
        rows = c.execute(
            "SELECT celular, canal FROM disparos WHERE data >= ? "
            "ORDER BY celular, data, hora, id", (_corte(dias),)).fetchall()
    contagem: dict = {}
    por_canal: dict = {}
    n_excedentes = 0
    custo_acum = 0.0
    for celular, canal in rows:
        contagem[celular] = contagem.get(celular, 0) + 1
        if contagem[celular] > limite:
            n_excedentes += 1
            v = custo_unitario(canal)
            custo_acum += v
            canal = canal or "(sem canal)"
            slot = por_canal.setdefault(canal, {"disparos": 0, "custo": 0.0})
            slot["disparos"] += 1
            slot["custo"] = round(slot["custo"] + v, 2)
    return {"n_excedentes": n_excedentes, "custo_excedente": round(custo_acum, 2),
            "por_canal": por_canal, "limite": limite, "dias": dias}


def estatisticas() -> dict:
    """Panorama do log (linhas, período coberto, celulares distintos)."""
    _init()
    with closing(_conn()) as c:
        total = c.execute("SELECT COUNT(*) FROM disparos").fetchone()[0]
        distintos = c.execute("SELECT COUNT(DISTINCT celular) FROM disparos").fetchone()[0]
        dmin, dmax = c.execute("SELECT MIN(data), MAX(data) FROM disparos").fetchone()
    return {"linhas": total, "celulares_distintos": distintos, "de": dmin, "ate": dmax}


def expurgar(dias: int = RETENCAO_DIAS) -> int:
    """Remove disparos mais antigos que `dias` (retenção/LGPD). Retorna nº removido."""
    _init()
    with closing(_conn()) as c:
        cur = c.execute("DELETE FROM disparos WHERE data < ?", (_corte(dias),))
        removidos = cur.rowcount
        c.commit()
    if removidos:
        log.info("🧹 Frequência: %d registro(s) antigos (> %d dias) expurgados.", removidos, dias)
    return removidos


# ─── CLI rápido (diagnóstico) ────────────────────────────────────────────────
if __name__ == "__main__":
    print("Banco:", DB_PATH)
    print("Estatísticas:", estatisticas())
    print("Distribuição (7 dias):", distribuicao())
    print("Custo total (7 dias):", custo_total(dias=7))
    print("Custo excedente (7 dias):", custo_excedente())
