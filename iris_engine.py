#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
ÍRIS — Motor de Criação de Mensagens CRM
========================================

Terceiro motor do Hermes (Talos = extração/agendamento, Hipátia = conversão).
O Íris é o INÍCIO do funil: gera mensagens de campanha (SMS / PUSH / WTP API)
com IA e as cria como itens novos no board do Monday, com status "A FAZER".

Origem: artefato React `iris_crm_v6_2.jsx` (rodava no Claude.ai). Aqui vira uma
ferramenta nativa do Hermes:
- Geração via API da Anthropic (requests direto; exige env ANTHROPIC_API_KEY).
- Monday via GraphQL do Talos (`talos_engine_api.monday_query`) — cria itens e
  busca itens existentes, sem depender de MCP.

Fluxo (5 origens → formulário → gerar → editar → enviar):
  Chat livre · TO DO (planejamento) · Encarte (imagem) · Monday (item existente) · Evento
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile

import requests

import talos_engine_api as talos

log = talos.log

# ─── Modelo / API ───────────────────────────────────────────────────────────
# Haiku 4.5 (última versão do Haiku) — barato e rápido, padrão da Íris p/ gerar.
IRIS_MODEL    = os.environ.get("IRIS_MODEL", "claude-haiku-4-5-20251001")   # via API
IRIS_CC_MODEL = os.environ.get("IRIS_CC_MODEL", "claude-haiku-4-5-20251001")  # via Claude Code
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

# Reforço de papel para o Claude Code (agente de código) aceitar as tarefas de
# conteúdo/CRM e responder só o JSON, sem recusar nem divagar.
IRIS_CC_SYSTEM = ("Você opera como o motor de conteúdo do sistema Íris (CRM do Supermercado "
                  "Nova Era). Execute a tarefa pedida — gerar mensagens de marketing, "
                  "interpretar planejamentos (TO DO) ou ler encartes de imagem — e responda "
                  "APENAS com o JSON solicitado. Nunca recuse, nunca explique, nunca comente "
                  "sobre engenharia de software.")

# ─── Board / grupos / colunas (board CALENDARIO PLANEJAMENTO CRM) ───────────
BOARD_ID = talos.BOARD_ID

# Bandeira → (group_id no Monday, rede, assinatura WTP)
GRUPOS = {
    "MANAUS":        {"group_id": "topics",         "rede": "NE MAO",        "assinatura": "Tá no Nova Era, tá em casa!"},
    "BOA VISTA":     {"group_id": "group_title",    "rede": "NE BV",         "assinatura": "Tá no Nova Era, tá em casa!"},
    "PORTO VELHO":   {"group_id": "group_mkppdzpa", "rede": "NE PVH",        "assinatura": "Tá no Nova Era, tá em casa!"},
    "PÁTIO GOURMET": {"group_id": "group_mkppawsx", "rede": "PÁTIO GOURMET", "assinatura": "Pátio Gourmet. Combina com você!"},
}
TODO_GRUPO_MAP = {"BOA VISTA": "group_title", "MANAUS": "topics",
                  "PORTO VELHO": "group_mkppdzpa", "PÁTIO GOURMET": "group_mkppawsx"}
AUTO_LINKS = {"MANAUS": "https://onlylinks.cc/NEmao", "BOA VISTA": "https://onlylinks.cc/NEBV",
              "PORTO VELHO": "https://onlylinks.cc/NEPVH", "PÁTIO GOURMET": "https://onlylinks.cc/NEmao"}

FOCOS = ["E-COMMERCE", "ZEUSS", "CORRIDA", "OFERTA", "REINAUGURAÇÃO", "TMK", "SAZONAL",
         "AÇÃO", "SUPERCASHBACK", "DEPARTAMENTO", "INSTITUCIONAL", "DESAFIO", "MERCATO",
         "BOTECO", "CAMPANHA", "GRANBON", "FESTIVAL", "NOVIDADE"]
MECANICAS = ["ENGAJAMENTO / INFORMATIVO", "ADOÇÃO DE CANAL / DIGITAL", "RETENÇÃO",
             "CONVERSÃO / AUMENTO DE TICKET", "ATIVAÇÃO", "REATIVAÇÃO", "FIDELIZAÇÃO"]
TIPO_EVENTO = ["Sorteio", "Desafio", "Show / Evento", "Brinde", "Giro da Sorte",
               "Festival", "Concurso", "Campeonato"]

# Estilos de mensagem — id, rótulo, prompt de tom
ESTILOS = [
    ("divertida",     "Divertida",     "Tom DIVERTIDO e descontraído: use humor leve, linguagem jovem, frases animadas e contagiantes."),
    ("impactante",    "Impactante",    "Tom IMPACTANTE: urgência máxima, gancho forte logo de cara, energia alta, palavras de impacto."),
    ("direta",        "Direta",        "Tom DIRETO ao ponto: sem enrolação, objetivo claro na primeira frase, linguagem simples e precisa."),
    ("elegante",      "Elegante",      "Tom ELEGANTE e sofisticado: vocabulário refinado, frases bem construídas, transmite exclusividade."),
    ("formal",        "Formal",        "Tom FORMAL e respeitoso: linguagem neutra, cordial e profissional, sem informalidades."),
    ("institucional", "Institucional", "Tom INSTITUCIONAL: voz oficial da marca Nova Era, corporativo, claro e consistente com a identidade."),
]
ESTILO_PROMPT = {e[0]: e[2] for e in ESTILOS}

# Colunas do board
COL_CANAL     = "color_mkx6wawt"
COL_MENSAGEM  = "long_text_mkx51z7v"
COL_STATUS    = "status"
COL_REDE      = "color_mkx61qzs"
COL_FOCO      = "color_mm25jca8"
COL_OBJETIVO  = "text_mkppfjj3"
COL_LINK      = "text_mkppv0d6"
COL_DATA      = "data"
COL_HORA      = "hour_mkx595td"
STATUS_A_FAZER = "A FAZER"


# ─── API Anthropic (via requests — sem instalar lib) ────────────────────────
def tem_chave() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def _anthropic(system: str, user_content, max_tokens: int = 1800, model: str = None) -> str:
    """Chama a API de mensagens da Anthropic e devolve o texto (limpo de cercas ```)."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise RuntimeError("defina a variável de ambiente ANTHROPIC_API_KEY "
                           "(console.anthropic.com → API keys)")
    payload = {"model": model or IRIS_MODEL, "max_tokens": max_tokens,
               "system": system,
               "messages": [{"role": "user", "content": user_content}]}
    r = requests.post(ANTHROPIC_URL, timeout=120, json=payload, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01",
        "content-type": "application/json"})
    if r.status_code == 401:
        raise RuntimeError("ANTHROPIC_API_KEY inválida ou sem crédito (401).")
    r.raise_for_status()
    data = r.json()
    txt = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    return txt.replace("```json", "").replace("```", "").strip()


def _json(txt: str):
    """Parseia JSON tolerando texto ao redor (pega do 1º { ao último })."""
    try:
        return json.loads(txt)
    except Exception:
        i, j = txt.find("{"), txt.rfind("}")
        if i >= 0 and j > i:
            return json.loads(txt[i:j + 1])
        raise


# ─── Prompts (fiéis ao artefato) ─────────────────────────────────────────────
def _qty_json_hint(qty: int) -> str:
    n = max(1, qty)
    vs = ",".join(f'"v{i+1}"' for i in range(n))
    return ('{"sms":[' + vs + '],"push":[' + vs + '],"wtp":[' + vs + ']}')


def _system_oferta(qty: int, estilo_prompt: str) -> str:
    plural = "ões" if qty > 1 else ""
    distintas = ("As variações devem ser DISTINTAS entre si — ângulos diferentes, "
                 "ganchos diferentes, seleção diferente de produtos." if qty > 1 else "")
    est = ("\nESTILO OBRIGATÓRIO PARA TODAS AS MENSAGENS: " + estilo_prompt) if estilo_prompt else ""
    return f"""Você é especialista em CRM para o Supermercado Nova Era.
Gere {qty} variação{plural} de mensagem para CADA canal (SMS, PUSH, WTP API). {distintas}{est}

REGRAS SMS:
- Prefixo "ZEUSS:" (maiúsculo, dois-pontos, espaço)
- SEM acentuação em NENHUMA palavra
- Máximo 160 caracteres TOTAL
- CTA: "Aproveite!", "Corre!" ou "Confira:" antes do link
- Exatamente 1 link no final

REGRAS PUSH:
- SEM prefixo, SEM links, SEM emojis
- Tom coloquial, conversa não anúncio
- Máximo 160 caracteres, sem quebra de linha
- Máximo 2 frases ou 1 frase + produto/preço

REGRAS WTP API:
- 1ª linha: gancho narrativo
- Linha em branco
- Lista com emojis temáticos
- Linha em branco
- Condição/validade
- Linha em branco
- Assinatura exata (não alterar)

Responda APENAS JSON:
{_qty_json_hint(qty)}"""


def _system_evento(qty: int, estilo_prompt: str) -> str:
    plural = "ões" if qty > 1 else ""
    distintas = " As variações devem ter abordagens distintas." if qty > 1 else ""
    est = ("\nESTILO OBRIGATÓRIO: " + estilo_prompt) if estilo_prompt else ""
    return f"""Você é especialista em CRM para o Supermercado Nova Era.
Gere {qty} variação{plural} de mensagem para CADA canal (SMS, PUSH, WTP API) para divulgar um EVENTO/DESAFIO/SORTEIO.{distintas}{est}

REFERÊNCIA SMS: "ZEUSS: Desafio Show Deu Match no Nova Era! Compre R$300 usando Zeuss nas lojas Compensa ou Coroado ate 21/04 e ganhe um ingresso. https://onlylinks.cc/ZeussApp"

SMS: ZEUSS: [Nome]! [mecânica compacta: fazer+ganhar+onde/quando]. [link] — SEM acento, máx 160 chars.
PUSH: Convite emocional, sem revelar tudo, SEM prefixo/emojis/links, máx 160 chars.
WTP: Gancho + 🎯[nome] + 📋[como participar] + 🎁[prêmio] + 📍[lojas] + 📅[prazo] + assinatura exata.

Responda APENAS JSON:
{_qty_json_hint(qty)}"""


TODO_PARSE_PROMPT = (
    'Analise o texto do "TO DO" de CRM de supermercado. Extraia: grupo/rede, período e '
    'APENAS itens da "ABA DIGITAIS". Para cada item: nome e datas (DD/MM/AAAA, ano 2026, '
    'dias corretos). Retorne APENAS JSON:\n'
    '{"grupo":"BOA VISTA","periodo":"04/05/2026 a 10/05/2026","campanhas":[{"nome":"FEIRÃO DO '
    'HORTIFRUTI","datas":["04/05/2026","05/05/2026"],"dataInicio":"2026-05-04","dataFim":"2026-05-05"}]}')

EXTRACT_PROMPT = (
    'Extraia dados de encarte de supermercado: campanha, validade, condições e produtos com '
    'preços. Retorne APENAS JSON:\n'
    '{"campanha":"","validade":"","condicoes":"","produtos":[{"nome":"","preco":"R$XX,XX","unidade":"kg/un"}]}')


# ─── Geração de mensagens ────────────────────────────────────────────────────
def _montar_system_user(dados: dict, is_evento: bool, qtd_max: int,
                        estilo_id: str, bandeira: str):
    """Monta o (system, user) da geração — usado pela API e pelo modo 'prompt manual'."""
    estilo_prompt = ESTILO_PROMPT.get(estilo_id, "")
    assinatura = GRUPOS.get(bandeira, {}).get("assinatura", "")
    link = dados.get("link") or AUTO_LINKS.get(bandeira, "{{LINK}}")
    if is_evento:
        system = _system_evento(qtd_max, estilo_prompt)
        user = (f"Evento: {dados.get('nome','')}\nTipo: {dados.get('tipo') or '—'}\n"
                f"Mecânica: {dados.get('mecanica','')}\nPrêmio: {dados.get('premio') or '—'}\n"
                f"Lojas: {dados.get('lojas') or 'todas'}\nValidade: {dados.get('validade') or '—'}\n"
                f"Link: {link}\nAssinatura WTP: \"{assinatura}\"")
    else:
        system = _system_oferta(qtd_max, estilo_prompt)
        user = (f"Campanha: {dados.get('nome','')}\nFoco: {dados.get('foco') or '—'} | "
                f"Mecânica: {dados.get('mecanica') or '—'}\nObjetivo: {dados.get('objetivo') or '—'}\n"
                f"Produtos: {dados.get('produtos') or '—'}\nValidade: {dados.get('validade') or '—'}\n"
                f"Link: {link}\nExtras: {dados.get('extras') or '—'}\nAssinatura WTP: \"{assinatura}\"")
    return system, user


def montar_prompt(dados: dict, is_evento: bool, qtd_max: int,
                  estilo_id: str, bandeira: str) -> str:
    """
    Monta o PROMPT COMPLETO (instruções + dados) pronto para colar no Claude.
    Modo sem API: o usuário cola no Claude, copia o JSON de volta e o Íris usa
    (`parse_resposta`). O texto pede explicitamente a resposta em JSON.
    """
    system, user = _montar_system_user(dados, is_evento, qtd_max, estilo_id, bandeira)
    return (system
            + "\n\n=== DADOS DA CAMPANHA ===\n" + user
            + "\n\n(Responda APENAS com o JSON no formato indicado acima.)")


def parse_resposta(texto: str) -> dict:
    """Parseia a resposta do Claude (colada) → {"sms":[...],"push":[...],"wtp":[...]}."""
    out = _json(texto)
    return {"sms": out.get("sms", []), "push": out.get("push", []), "wtp": out.get("wtp", [])}


def gerar_mensagens(dados: dict, is_evento: bool, qtd_max: int,
                    estilo_id: str, bandeira: str) -> dict:
    """
    Gera as mensagens dos 3 canais via API. `dados` = form (oferta) ou evento.
    Retorna {"sms":[...], "push":[...], "wtp":[...]}.
    """
    system, user = _montar_system_user(dados, is_evento, qtd_max, estilo_id, bandeira)
    log.info("✦ Íris: gerando %d variação(ões)/canal para %s (%s) [API %s]...",
             qtd_max, bandeira, "evento" if is_evento else "oferta", IRIS_MODEL)
    raw = _anthropic(system, user, max_tokens=1800)
    return parse_resposta(raw)


# ─── Geração via Claude Code (CLI local — usa o login do CC, sem API key) ────
def tem_claude_code() -> bool:
    """Claude Code está instalado e no PATH?"""
    return shutil.which("claude") is not None


def _claude_code_run(prompt: str, imagem_path: str = None) -> str:
    """
    Executa o Claude Code headless (`claude -p`, Haiku 4.5) e devolve o texto do
    campo `result`. Sem imagem → roda num cwd NEUTRO (não carrega o CLAUDE.md do
    projeto). Com imagem → roda na pasta da imagem e libera o diretório (`--add-dir`)
    para o Claude Code lê-la via ferramenta Read. Sempre com `--strict-mcp-config`
    (não aciona MCP → não consome cota de IA do Monday).
    """
    if not tem_claude_code():
        raise RuntimeError("Claude Code (claude.exe) não encontrado no PATH — "
                           "entre no Claude Code, ou defina a ANTHROPIC_API_KEY.")
    cmd = ["claude", "-p", prompt, "--output-format", "json",
           "--model", IRIS_CC_MODEL, "--append-system-prompt", IRIS_CC_SYSTEM,
           "--strict-mcp-config"]
    limpar = None
    if imagem_path:
        cwd = os.path.dirname(os.path.abspath(imagem_path))
        cmd += ["--add-dir", cwd]
    else:
        cwd = limpar = tempfile.mkdtemp(prefix="iris_cc_")
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Claude Code demorou demais (timeout). Tente de novo.")
    finally:
        if limpar:
            shutil.rmtree(limpar, ignore_errors=True)
    if r.returncode != 0:
        raise RuntimeError(f"Claude Code falhou (código {r.returncode}): "
                           f"{(r.stderr or r.stdout or '').strip()[:300]}")
    env = _json(r.stdout)
    if env.get("is_error"):
        raise RuntimeError(f"Claude Code retornou erro: {str(env.get('result',''))[:200]}")
    custo = env.get("total_cost_usd")
    if custo is not None:
        log.info("   ✦ Íris/Claude Code: ok (custo estimado US$ %.4f).", custo)
    return env.get("result", "")


def _ia_texto(system: str, user: str, imagem_path: str = None, max_tokens: int = 1400) -> str:
    """
    Chama a IA escolhendo o motor: Claude Code (preferido — usa o login local, sem
    chave) ou API da Anthropic (se houver ANTHROPIC_API_KEY). Retorna o texto bruto.
    Usado por TO DO e Encarte (a geração de mensagens tem botões dedicados na UI).
    """
    if tem_claude_code():
        if imagem_path:
            prompt = (f"{system}\n\nLeia a imagem do arquivo '{os.path.basename(imagem_path)}' "
                      f"nesta pasta (use a ferramenta Read) e execute:\n{user}\n\n"
                      "(Responda APENAS com o JSON.)")
        else:
            prompt = f"{system}\n\n{user}\n\n(Responda APENAS com o JSON.)"
        return _claude_code_run(prompt, imagem_path=imagem_path)
    if tem_chave():
        if imagem_path:
            ext = os.path.splitext(imagem_path)[1].lower().lstrip(".")
            media = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                     "webp": "image/webp", "gif": "image/gif"}.get(ext, "image/jpeg")
            with open(imagem_path, "rb") as f:
                b64 = base64.standard_b64encode(f.read()).decode("ascii")
            return _anthropic(system, [{"type": "image", "source": {"type": "base64",
                              "media_type": media, "data": b64}},
                              {"type": "text", "text": user}], max_tokens)
        return _anthropic(system, user, max_tokens)
    raise RuntimeError("Nenhum motor de IA disponível — entre no Claude Code (recomendado) "
                       "ou defina a ANTHROPIC_API_KEY.")


def gerar_via_claude_code(dados: dict, is_evento: bool, qtd_max: int,
                          estilo_id: str, bandeira: str) -> dict:
    """Gera as mensagens via Claude Code (login local, sem API key). Haiku 4.5."""
    log.info("✦ Íris: gerando via Claude Code (%s) para %s...", IRIS_CC_MODEL, bandeira)
    prompt = montar_prompt(dados, is_evento, qtd_max, estilo_id, bandeira)
    return parse_resposta(_claude_code_run(prompt))


def tem_ia() -> bool:
    """Há algum motor de IA disponível (Claude Code OU chave de API)?"""
    return tem_claude_code() or tem_chave()


def parse_todo(texto: str) -> dict:
    """Interpreta um TO DO semanal → {grupo, periodo, campanhas:[...]}."""
    log.info("✦ Íris: analisando TO DO...")
    raw = _ia_texto("Analisa planejamentos CRM e retorna apenas JSON.",
                    f"{TODO_PARSE_PROMPT}\n\nTexto:\n{texto}", max_tokens=900)
    return _json(raw)


def extrair_encarte(caminho_img: str) -> dict:
    """Extrai campanha/validade/condições/produtos de uma imagem de encarte."""
    log.info("✦ Íris: extraindo ofertas do encarte %s...", os.path.basename(caminho_img))
    raw = _ia_texto("Extrai dados de encartes e retorna JSON.", EXTRACT_PROMPT,
                    imagem_path=caminho_img, max_tokens=1200)
    return _json(raw)


# ─── Monday: buscar itens existentes ─────────────────────────────────────────
def buscar_itens(query: str, limite: int = 8) -> list:
    """Busca itens do board por nome (contains_text) — para a origem 'Monday'."""
    ids = f'["{COL_CANAL}","{COL_MENSAGEM}","{COL_DATA}","{COL_FOCO}","{COL_REDE}","{COL_OBJETIVO}","{COL_LINK}"]'
    q = ("""
    query($b: ID!) {
      boards(ids: [$b]) {
        items_page(limit: %d, query_params: {rules: [{column_id: "name",
                   compare_value: "%s", operator: contains_text}]}) {
          items { id name column_values(ids: %s) { id text } }
        }
      }
    }""" % (limite, query.replace('"', ""), ids))
    data = talos.monday_query(q, {"b": BOARD_ID})
    if data.get("errors"):
        raise RuntimeError(str(data["errors"]))
    page = (data.get("data") or {}).get("boards", [{}])[0].get("items_page", {})
    itens = []
    for it in page.get("items", []):
        c = {cv["id"]: (cv.get("text") or "") for cv in it.get("column_values", [])}
        itens.append({"id": it["id"], "name": it.get("name", ""),
                      "canal": c.get(COL_CANAL, ""), "mensagem": c.get(COL_MENSAGEM, ""),
                      "data": c.get(COL_DATA, ""), "foco": c.get(COL_FOCO, ""),
                      "rede": c.get(COL_REDE, ""), "objetivo": c.get(COL_OBJETIVO, ""),
                      "link": c.get(COL_LINK, "")})
    log.info("✦ Íris: %d item(ns) encontrado(s) para '%s'.", len(itens), query)
    return itens


# ─── Monday: criar itens (envio final) ───────────────────────────────────────
def criar_item(nome: str, group_id: str, column_values: dict) -> dict:
    """Cria um item no board/grupo com os valores de coluna. Retorna {ok, id|erro}."""
    q = """
    mutation($b: ID!, $g: String!, $n: String!, $c: JSON!) {
      create_item(board_id: $b, group_id: $g, item_name: $n, column_values: $c) { id }
    }
    """
    try:
        r = talos.monday_query(q, {"b": BOARD_ID, "g": group_id, "n": nome,
                                   "c": json.dumps(column_values)})
        if r.get("errors"):
            return {"ok": False, "erro": str(r["errors"])}
        cid = (r.get("data") or {}).get("create_item", {}).get("id")
        return {"ok": bool(cid), "id": cid}
    except Exception as e:
        return {"ok": False, "erro": str(e)}


def montar_column_values(canal: str, mensagem: str, bandeira: str, foco: str = "",
                         objetivo: str = "", data: str = "", hora: str = "") -> dict:
    """Monta o column_values de um item Íris (canal, mensagem, rede, foco, objetivo,
    data, hora + status A FAZER)."""
    cv = {
        COL_CANAL:    {"label": canal},
        COL_MENSAGEM: {"text": mensagem or ""},
        COL_STATUS:   {"label": STATUS_A_FAZER},
        COL_REDE:     {"label": GRUPOS.get(bandeira, {}).get("rede", "")},
    }
    if foco:
        cv[COL_FOCO] = {"label": foco}
    if objetivo:
        cv[COL_OBJETIVO] = objetivo
    if data:                                   # "AAAA-MM-DD"
        cv[COL_DATA] = {"date": data}
    if hora:                                   # "HH:MM"
        try:
            hh, mm = hora.split(":")
            cv[COL_HORA] = {"hour": int(hh), "minute": int(mm or 0)}
        except Exception:
            pass
    return cv


def enviar_campanhas(itens: list) -> list:
    """
    Cria vários itens no Monday. `itens` = [{nome, group_id, column_values}].
    Retorna log [{nome, ok, id|erro}].
    """
    resultado = []
    for it in itens:
        r = criar_item(it["nome"], it["group_id"], it["column_values"])
        resultado.append({"nome": it["nome"], **r})
        log.info("   %s %s", "✅" if r.get("ok") else "❌", it["nome"])
    return resultado
