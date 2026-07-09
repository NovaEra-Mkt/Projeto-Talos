#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════╗
║   TALOS — Plano B: Qlik Engine API (WebSocket / JSON-RPC)       ║
║   Nova Era Supermercados                                         ║
║                                                                  ║
║   Não usa Selenium. Comunica diretamente com o motor do Qlik    ║
║   via WebSocket, reutilizando a sessão do Chrome logado.        ║
║                                                                  ║
║   PRÉ-REQUISITOS (verificar com suporte ZeusApp):               ║
║   ✔ Engine API habilitada no servidor                           ║
║   ✔ Acesso WebSocket não bloqueado por proxy/firewall           ║
║   ✔ Seu usuário tem permissão de leitura no app                 ║
╚══════════════════════════════════════════════════════════════════╝

INSTALAÇÃO:
    pip install websockets requests pandas openpyxl python-dateutil
    pip install selenium   ← só para capturar cookies do Chrome logado

USO:
    # Testar conectividade com o Qlik Engine (sem filtros)
    python talos_engine_api.py --ping

    # Listar campos disponíveis no app
    python talos_engine_api.py --campos

    # Processar uma campanha (busca do Monday + aplica filtros + exporta)
    python talos_engine_api.py --token SEU_TOKEN --campanha ID_DO_ITEM

    # Modo dry-run (só lista campanhas do Monday, não abre Qlik)
    python talos_engine_api.py --token SEU_TOKEN --dry-run

    # Listar todos os bookmarks do app com nome e ID
    python talos_engine_api.py --bookmarks

    # ── ETAPA 2: Agendamento Monday → CMS (não usa Qlik) ──────────────────
    # Agenda no CMS todas as campanhas com status BASE ANALISADA + canal PUSH
    python talos_engine_api.py --token SEU_TOKEN --agendar

    # Agendar uma campanha específica pelo ID
    python talos_engine_api.py --token SEU_TOKEN --agendar --campanha ID_DO_ITEM

    # Pré-requisitos para --agendar:
    #   pip install playwright
    #   setx CMS_USER "seu.usuario@novaera.com.br"
    #   setx CMS_PASSWORD "sua_senha"
"""

import asyncio
import json
import logging
import os
import sys
import time
import argparse
from pathlib import Path
from datetime import datetime, date
from dateutil.relativedelta import relativedelta

import requests
import pandas as pd
import websockets

# ─── Logging ─────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("talos_api")

# ─── Configurações ────────────────────────────────────────────────────────────
MONDAY_API_TOKEN = os.environ.get("MONDAY_API_TOKEN", "SEU_TOKEN_AQUI")
BOARD_ID         = "8651864894"
API_URL          = "https://api.monday.com/v2"

QLIK_HOST   = "qlik.zeussapp.com.br"
QLIK_APP_ID = "2955a8ac-b271-49d3-bc09-bf3470f59709"
QLIK_WSS    = f"wss://{QLIK_HOST}/app/{QLIK_APP_ID}"
QLIK_HTTPS  = f"https://{QLIK_HOST}"

# ID fixo do objeto "Base de Números" na sheet "BASE DE NÚMEROS PARA DISPARO"
# Confirmado via --objetos em 2026-04-11
QLIK_SHEET_DISPARO  = "bf453004-0e5e-44c6-a872-7e36efd97f4b"
QLIK_OBJ_BASE_ID    = "0787fc61-c6b2-4c91-999c-80d3d3844c5e"

# Campos Opcionais Preenchidos do Cliente — filtro novo na aba de disparo.
# Rótulo no Qlik: "Campos Op. Preenc. Cli." | campo real no modelo: "Campos Op Preenc Cli".
# A opção de "cadastro completo" (todos os campos) — texto EXATO lido do Qlik 2026-06
# (contém 'Gênero', 'Nº' e espaço duplo em 'CEP,  End'); a seleção casa por qText exato.
CAMPO_PREENC_CLI         = "Campos Op Preenc Cli"
PREENC_CADASTRO_COMPLETO = "CPF, Data Nasc, Gênero, Est Civil, CEP,  End, Nº End, Bairro, Cid, UF"

# Filterpane principal na sheet de disparo — confirmado via dump completo 2026-04-14
# Este é o OBJETO PAI que contém os 18 listboxes de filtro.
# Filhos de filterpane têm suas definições em qChildListDef do PAI, não em seus
# próprios property trees — por isso GetListObjectData deve ser chamado no PAI.
QLIK_FILTERPANE_ID   = "PDYXB"

# Objetos listbox do filterpane PDYXB — qIds confirmados via dump 2026-04-14
QLIK_LISTBOX_MES_ANO = "081ad105-ea15-41c9-bb0a-7fa7d0677fb0"  # "Mês Ano" — 40 valores
QLIK_LISTBOX_ANO_MOV = "924cb045-254b-448f-8f84-32a33d027760"  # "Ano"     —  4 valores
QLIK_LISTBOX_MES_MOV = "0ace23ea-234a-481d-b40c-64e8de697c57"  # "Mês"     — 12 valores
QLIK_LISTBOX_DATA    = "2dfb0d56-0980-4412-a15e-48e2cfd9d2a8"  # "Data"    — 1188 valores

PASTA_BASE     = Path(__file__).parent / "campanhas"   # relativo à pasta do Hermes (portável entre contas/PCs)
PASTA_DOWNLOAD = Path.home() / "Downloads"
# Screenshots de debug do CMS — pasta gravável e absoluta (não depende do CWD)
PASTA_SHOTS    = Path(__file__).parent / "screenshots"

# IDs das colunas Monday (iguais ao Plano C)
COL_STATUS     = "status"
COL_CANAL      = "color_mkx6wawt"
COL_REDE       = "color_mkx61qzs"
COL_CLUSTER    = "text_mkwzb4st"
COL_REFERENCIA = "formula_mkx61fj4"
COL_ARQUIVOS   = "file_mksycwpy"
COL_DATA       = "data"
COL_HORA       = "hour_mkx595td"
COL_MENSAGEM   = "long_text_mkx51z7v"
COL_VOLUME     = "numeric_mkx5j7fk"

STATUS_PLANEJADO    = "PLANEJADO CRM"
STATUS_BASE_ANALIS  = "BASE ANALISADA"
STATUS_ENVIADO      = "ENVIADO"

REDE_MAP = {
    "MANAUS":        "5 - Nova Era Manaus",
    "BOA VISTA":     "7 - Nova Era Boa Vista",
    "PORTO VELHO":   "8 - Nova Era Porto Velho",
    "PÁTIO GOURMET": "2 - Patio Gourmet",
}

# ─── Configurações CMS Zeuss — Agendamento de Mensagens ───────────────────────
CMS_URL      = "https://cms.zeussapp.com.br"
CMS_USER     = os.environ.get("CMS_USER",     "")
CMS_PASSWORD = os.environ.get("CMS_PASSWORD", "")

# eMercado — Gestor de Campanhas (agendamento de SMS)
GC_URL       = "https://gc.emercado.digital"
GC_USER      = os.environ.get("GC_USER",     "")
GC_PASSWORD  = os.environ.get("GC_PASSWORD", "")

# Mapeamento: grupo Monday (maiúsculo) → label exato da Rede no dropdown CMS
CMS_REDE_MAP: dict[str, str] = {
    "MANAUS":        "Nova Era Manaus",
    "BOA VISTA":     "Nova Era Boa Vista",
    "PORTO VELHO":   "Nova Era Porto Velho",
    "PÁTIO GOURMET": "Patio Gourmet",
}

# ─── Mapa de lojas — keyword do cluster → qText exato do campo 'Loja Preferida' ─
# Campo é texto puro (qNum = NaN) — seleção via qIsNumeric: False.
# Para adicionar: rode --lojas (com --rede se quiser filtrar) e copie o qText exato.
# A keyword deve ser única o suficiente para não colidir com outros termos do cluster.
LOJA_MAP: dict[str, str] = {
    # keyword no cluster          : qText exato do campo 'Loja Preferida' no Qlik
    # Fonte: Workbook1.xlsx (2026-05-07) — mapeamento feito por Pedro Guedes
    "FLORES":            "10 - Superatacado - Flores",
    "GRANDE CIRCULAR":   "11 - Superatacado - Grande Circular",
    "DJALMA":            "12 - Patio Gourmet Djalma",
    "VIA NORTE":         "13 - Superatacado - Via Norte",
    "VIVER MELHOR":      "18 - Viver Melhor",
    "ADRIANOPOLIS":      "20 - Patio Gourmet Adrianopolis",
    "ADRIANÓPOLIS":      "20 - Patio Gourmet Adrianopolis",
    "MORADA DO SOL":     "22 - Patio Gourmet Morada Sol",
    "AV. BRASIL":        "26 - Mercantil Nova Era Brasil",
    "JATUARANA":         "27 - Mercantil Nova Era Jatuar",
    "IMIGRANTES":        "28 - Mercantil Nova Era Imigra",
    "TORRES":            "31 - Superatacado - Torres",
    "CENTRO":            "32 - Superatacado - Centro",
    "BARREIRA":          "33 - Superatacado - Barreira",
    "SILVES":            "34 - Superatacado - Silves",
    "CIDADE DE DEUS":    "35 - Superatacado - Cid. Deus",
    "C.PONTE":           "36 - Superatacado - C. Ponte",
    "JARDIM":            "39 - Mercantil Nova Era Ltda",
    "CANTUARIA":         "41 - Mercantil Nova Era Cantuaria",
    "SANTA TEREZA":      "43 - Mercantil Nova Era Santa Tereza",
    "PONTA NEGRA":       "44 - Mercantil Nova Era Ltda",
    "ALVORADA":          "52 - Superatacado - Alvorada",
    "CIDADE NOVA":       "53 - Mercantil Nova Era Ltda Cid No",
    "MAX TEIXEIRA":      "54 - Superatacado Max Teixeira",
    "DOM PEDRO":         "55 - Superatacado Dom Pedro",
    "COROADO":           "56 - Superatacado Coroado",
    "PARQUE 10":         "57 - Superatacado Nova Era Torres 2",
    "NILTON LINS":       "58 - Superatacado Nova Era Nilton Lins",
    "COMPENSA":          "7 - Superatacado - Compensa",
    # ── ADICIONE AQUI novas lojas conforme necessário ───────────────────────────
}

# ─── Grupos de lojas — keyword → lista de qTexts do campo 'Loja Preferida' ──────
# Usado quando o cluster menciona um conjunto de lojas (ex: "LOJAS ATACK").
# Verificado ANTES de LOJA_MAP em interpretar_cluster() — grupos têm precedência.
LOJA_GRUPO_MAP: dict[str, list[str]] = {
    "LOJAS ATACK": [
        "54 - Superatacado Max Teixeira",
        "55 - Superatacado Dom Pedro",
        "56 - Superatacado Coroado",
        "57 - Superatacado Nova Era Torres 2",
        "58 - Superatacado Nova Era Nilton Lins",
    ],
    "LOJAS EX-ATACK": [
        "54 - Superatacado Max Teixeira",
        "55 - Superatacado Dom Pedro",
        "56 - Superatacado Coroado",
        "57 - Superatacado Nova Era Torres 2",
        "58 - Superatacado Nova Era Nilton Lins",
    ],
}

VOLUME_ALVO = {
    "PUSH":        (70000, 90000),
    "SMS":         (0,     20000),
    "WTP API":     (0,      2000),
    "WTP EMERCADO":(0,     20000),
}

HIERARQUIA_ALTO_GRAU = ["Hera", "Poseidon", "Hades", "Atena", "Apollo"]

# qNums confirmados via --grau em 2026-05-07 (estado limpo, sem filtros ativos)
# Hardcoded para garantir seleção correta mesmo em estados filtrados onde
# Poseidon/Hades/etc. aparecem como "excluídos" e não são retornados pelo HyperCube.
GRAU_QNUM: dict[str, int] = {
    "Hera":     1,
    "Poseidon": 2,
    "Hades":    3,
    "Atena":    4,
    "Apollo":   5,
}

# ─── Bookmarks de produto (marcadores publicados no Qlik) ─────────────────────
# IDs obtidos via: python talos_engine_api.py --bookmarks  (2026-05-05)
# Cada entrada mapeia o nome do marcador ao seu qId no app.
# Para adicionar novos: crie o marcador no Qlik (publicado), rode --bookmarks,
# adicione aqui e atualize a detecção na Regra 4 de interpretar_cluster().
BOOKMARKS_PRODUTO: dict[str, str] = {
    "TALOS_ADEGA":                      "5b2d202c-71df-4c34-ae54-d5daf0523446",
    "TALOS_AÇOUGUE_BEBIDAS_FRIOS":     "db10547c-b890-4d6e-b433-d6952a5a47cd",  # combinado: açougue + bebidas + frios
    "TALOS_KIT_FUTEBOL":               "a7f668d5-7fdd-449a-adb0-9c096007131c",  # combinado: açougue + bebidas + salgadinhos
    "TALOS_AÇOGUE_BEBIDAS_ALCOOLICAS":  "66ff5eb5-5bb1-4b37-9fc8-baf2ee06ed8a",  # combinado: açougue + bebidas
    "TALOS_AÇOUGUE_FLV":               "51f736e6-e96a-4fec-96ac-f5fcecc4193f",  # combinado: açougue + flv
    "TALOS_AÇOUGUE_PADARIA":           "5d43e7a9-b3a4-4aac-a6e9-983fcefc85ff",  # combinado: açougue + padaria
    "TALOS_VINHOS_QUEIJOS":            "19af5610-471f-49cd-9d55-cb392666f686",  # combinado: vinhos + queijos
    "TALOS_VINHOS_CHOCOLATES":         "b3dc9e16-0025-486d-add7-24ff0382c494",  # combinado: vinhos + chocolates
    "TALOS_FLV_SAUDABILIDADE":         "0e4c4529-3005-4e86-ae39-7e64f1359d9e",  # combinado: flv + saudabilidade
    "TALOS_MERCEARIA_BEBIDAS":         "4b6498f7-f49a-4813-87f0-11d34274eee1",  # combinado: mercearia + bebidas (não-alcoólicas)
    "TALOS_MERCEARIA_FLV":             "e9bbc436-4c96-4cc3-b8bb-ee0fd3e149cb",  # combinado: mercearia + flv
    "TALOS_MERCEARIA_AÇOUGUE":         "fa746818-ac39-4253-ba2c-4520d42758fd",  # combinado: mercearia + açougue
    "TALOS_AÇOUGUE_PEIXARIA":           "59cf7d33-f2ba-4147-9249-f48efb3540de",  # combinado: açougue + peixaria
    "TALOS_PEIXARIA_BEBIDAS_ALCOOLICAS": "0e69a783-d44f-4ec9-97a8-9bf9f68f8e7e",  # combinado: peixaria + bebidas alcoólicas
    "TALOS_MERCEARIA_LATICINIOS":      "33714dd8-e6db-493f-92eb-9b10021c0fd0",  # combinado: mercearia + laticínios (frios & laticínios)
    "TALOS_LATICINIOS_BOMBONIER":     "bba76743-5608-41c6-845d-f95c2a2139f3",  # combinado: laticínios + bomboniere
    "TALOS_BOMBONIER_SORVETE":        "9570e610-e183-4474-9c64-ba76bff6c681",  # combinado: bombonier + sorvetes
    "TALOS_PADARIA_LANCHONETE":        "09011172-fd1e-4149-aca3-a7f5af95543a",  # combinado: padaria + lanchonete (food stations)
    "TALOS_AÇOUGUE_SAUDABILIDADE":     "184318d5-84ba-4032-9990-43b43f4ce3e3",  # combinado: açougue + saudabilidade
    "TALOS_KIT_NAMORADOS":             "765c0e12-f21c-4ea0-8051-064b0ba9bc91",  # combinado: floricultura + adega + chocolate
    "TALOS_ADEGA_IMPORTADOS":          "3ff64b9c-2e9a-475f-8e41-7b1ab63dbfac",  # combinado: adega + importados
    "TALOS_ALBUM_FIGURINHAS_COPA":     "f7ddab13-2562-4574-b666-b7355c06daf3",  # combinado: álbum + figurinhas Copa 2026
    "TALOS_BAZAR_ELETRO":               "7334927c-dee5-47a6-9917-48b1111620fa",
    "TALOS_BEBIDAS_ALCOOLICAS":         "75581808-1d8c-49a5-af94-16656677892e",
    "TALOS_CAFETEIRA":                  "139076f0-76f6-4e17-9251-c5c3f951e208",
    "TALOS_CAFE":                       "4319be67-6a99-4ad3-bc70-f17e6a7cb4ec",
    "TALOS_CHOCOLATE":                  "398836e1-d06c-4666-b82b-73262902f63a",  # antes: TALOS_BOMBONIER
    "TALOS_CONFEITARIA":                "d2df4b18-30d5-4917-8d60-af4564490134",
    "TALOS_FLV":                        "169b3329-de69-4ff8-962a-334898e6fab7",
    "TALOS_FRALDAS":                    "889db1d4-329d-410d-b08f-c849c9352f07",
    "TALOS_INFANTIL":                   "a2348c8f-990b-4e8d-9e97-1edf51b46a93",
    "TALOS_COMIDA_CONGELADA":           "81450ab5-ea4c-4e4a-841f-21e6841b0363",
    "TALOS_MERENDEIRA":                 "50c49c0e-c90e-4451-92f9-cedc961586dd",
    "TALOS_PERFUMARIA":                 "25d574f0-ed7f-4b49-acab-b17955125b74",
    "TALOS_PERFUMARIA_CHOCOLATE":       "8e6b8360-4088-4e07-88f8-774f9b0c3138",  # combinado: perfumaria + chocolate
    "TALOS_PERFUMARIA_LIMPEZA":         "f267b739-fbea-49ec-8413-2f5474f82ae2",
    "TALOS_PETISCOS":                   "81f689c2-c31e-4385-aad5-8be026b7261f",  # combinado: conveniência + salgadinhos
    "TALOS_PET_SHOP":                   "4eaa3331-d4ea-4433-8a8a-751e3b70ec03",
    "TALOS_SAUDAVEL":                   "d0e85d0f-c1b1-4f30-b10f-7b267fead1ba",
}

# ─── Regra 4 data-driven: marcadores em bookmarks.json ──────────────────────────
# A interpretação de produtos (Regra 4) é resolvida por regras editáveis no app.
# bookmarks.json é a fonte editável; se não existir, é criado a partir do seed abaixo.
BOOKMARKS_JSON = Path(__file__).parent / "bookmarks.json"

# Grupos de sinônimos (idênticos às flags _tem_* do interpretar_cluster)
_SYN = {
    "ACOUGUE":      ["AÇOUGUE", "ACOUGUE", "CARNE"],
    "BEBIDAS_ALC":  ["BEBIDAS ALCOOLICAS", "BEBIDAS ALCOÓLICAS", "BEBIDA ALCOÓLICA"],
    "FLV":          ["FLV"],
    "PERF":         ["PERFUMARIA"],
    "LIMPEZA":      ["LIMPEZA"],
    "PADARIA":      ["PADARIA"],
    "VINHOS":       ["VINHOS", "VINHO"],
    "QUEIJOS":      ["QUEIJOS", "QUEIJO"],
    "CHOCOLATE":    ["CHOCOLATE", "CHOCOLATES", "PASCOA", "PÁSCOA", "BOMBONIER", "BOMBONIERE"],
    "SAUD":         ["SAUDABILIDADE", "SAUDÁVEL", "SAUDAVEL", "FITNESS", "LACTEOS", "LÁCTEOS", "PROTEICOS"],
    "MERCEARIA":    ["MERCEARIA"],
    "PEIXARIA":     ["PEIXARIA", "PEIXE", "PEIXES"],
    "LATICINIOS":   ["LATICINIOS", "LATICÍNIOS", "LATICIONIOS", "FRIOS"],
    "LANCHONETE":   ["LANCHONETE", "LANCHONETES", "FOOD STATION", "FOOD STATIONS"],
    "IMPORTADOS":   ["IMPORTADOS", "IMPORTADO"],
    "ADEGA":        ["ADEGA"],
    "ALBUM":        ["ALBUM", "ÁLBUM", "ALBUNS", "ÁLBUNS"],
    "FIGURINHA":    ["FIGURINHA", "FIGURINHAS"],
    "BEBIDAS_GERAL":["BEBIDAS"],
    "SALGADINHOS":  ["SALGADINHOS", "SALGADINHO"],
    "CONVENIENCIA": ["CONVENIÊNCIA", "CONVENIENCIA"],
    "PETISCOS":     ["PETISCOS", "PETISCO"],
    "FLORICULTURA": ["FLORICULTURA"],
    "SORVETE":      ["SORVETE", "SORVETES"],
}


def _grp(a):
    return list(_SYN[a]) if isinstance(a, str) else list(a)


def _cond(*args):
    """Uma condição = lista de grupos (todos devem estar presentes — AND)."""
    return [_grp(a) for a in args]


# Ordem = precedência (replica a cadeia if/elif original). (nome, condições, excluir)
_BOOKMARKS_SEED_DEF = [
    ("TALOS_ALBUM_FIGURINHAS_COPA", [_cond("ALBUM", "FIGURINHA")], []),
    ("TALOS_VINHOS_CHOCOLATES",     [_cond("VINHOS", "CHOCOLATE")], []),
    ("TALOS_VINHOS_QUEIJOS",        [_cond("VINHOS", "QUEIJOS")], []),
    ("TALOS_FLV_SAUDABILIDADE",     [_cond("FLV", "SAUD")], []),
    ("TALOS_MERCEARIA_BEBIDAS",     [_cond("MERCEARIA", "BEBIDAS_GERAL")], []),
    ("TALOS_MERCEARIA_FLV",         [_cond("MERCEARIA", "FLV")], []),
    ("TALOS_MERCEARIA_AÇOUGUE",     [_cond("MERCEARIA", "ACOUGUE")], []),
    ("TALOS_MERCEARIA_LATICINIOS",  [_cond("MERCEARIA", "LATICINIOS")], []),
    ("TALOS_LATICINIOS_BOMBONIER",  [_cond("LATICINIOS", "CHOCOLATE")], []),
    ("TALOS_BOMBONIER_SORVETE",     [_cond("CHOCOLATE", "SORVETE")], []),
    ("TALOS_PADARIA_LANCHONETE",    [_cond("PADARIA", "LANCHONETE")], []),
    ("TALOS_AÇOUGUE_PADARIA",       [_cond("ACOUGUE", "PADARIA")], []),
    ("TALOS_AÇOUGUE_FLV",           [_cond("ACOUGUE", "FLV")], []),
    ("TALOS_AÇOUGUE_SAUDABILIDADE", [_cond("ACOUGUE", "SAUD")], []),
    ("TALOS_AÇOUGUE_BEBIDAS_FRIOS", [_cond("ACOUGUE", "BEBIDAS_GERAL", "LATICINIOS")], []),
    ("TALOS_KIT_FUTEBOL",           [_cond(["KIT FUTEBOL"]),
                                     _cond("ACOUGUE", "BEBIDAS_GERAL", "SALGADINHOS")], []),
    ("TALOS_PETISCOS",              [_cond("PETISCOS"),
                                     _cond("CONVENIENCIA", "SALGADINHOS")], []),
    ("TALOS_AÇOGUE_BEBIDAS_ALCOOLICAS", [_cond("ACOUGUE", "BEBIDAS_ALC")], []),
    ("TALOS_AÇOUGUE_PEIXARIA",      [_cond("ACOUGUE", "PEIXARIA")], []),
    ("TALOS_PEIXARIA_BEBIDAS_ALCOOLICAS", [_cond("PEIXARIA", "BEBIDAS_ALC")], []),
    ("TALOS_PERFUMARIA_CHOCOLATE",  [_cond("PERF", "CHOCOLATE")], []),
    ("TALOS_PERFUMARIA_LIMPEZA",    [_cond("PERF", "LIMPEZA")], []),
    ("TALOS_KIT_NAMORADOS",         [_cond(["KIT NAMORADOS"]),
                                     _cond("FLORICULTURA", "ADEGA", "CHOCOLATE")], []),
    ("TALOS_ADEGA_IMPORTADOS",      [_cond("ADEGA", "IMPORTADOS")], []),
    # Individuais
    ("TALOS_PERFUMARIA",            [_cond("PERF")], []),
    ("TALOS_BEBIDAS_ALCOOLICAS",    [_cond("BEBIDAS_ALC")], []),
    ("TALOS_ADEGA",                 [_cond("ADEGA")], []),
    ("TALOS_CONFEITARIA",           [_cond(["CONFEITARIA"])], []),
    ("TALOS_BAZAR_ELETRO",          [_cond(["BAZAR", "ELETRO"])], []),
    ("TALOS_FLV",                   [_cond("FLV")], []),
    ("TALOS_FRALDAS",               [_cond(["FRALDAS", "FRALDA", "FRAUDAS", "FRAUDA"])], []),  # FRAUDAS = erro comum de FRALDAS
    ("TALOS_INFANTIL",              [_cond(["INFANTIL"])], []),
    ("TALOS_SAUDAVEL",              [_cond("SAUD")], []),
    ("TALOS_CHOCOLATE",             [_cond("CHOCOLATE")], []),
    ("TALOS_CAFETEIRA",             [_cond(["CAFETEIRA"])], []),
    ("TALOS_CAFE",                  [_cond(["CAFÉ", "CAFE"])], []),
    ("TALOS_MERENDEIRA",            [_cond(["MERENDEIRA"])], []),
    ("TALOS_COMIDA_CONGELADA",      [_cond(["COMIDA CONGELADA", "CONGELADOS", "CONGELADO", "CONGELADA"])], []),
    ("TALOS_PET_SHOP",              [_cond(["PET"])], list(_SYN["PETISCOS"])),  # excluir PETISCOS
]


def _bookmarks_seed() -> list:
    """Constrói a lista de marcadores-semente (com qid de BOOKMARKS_PRODUTO)."""
    seed = []
    for i, (nome, conds, excl) in enumerate(_BOOKMARKS_SEED_DEF, start=1):
        seed.append({
            "nome": nome,
            "qid": BOOKMARKS_PRODUTO.get(nome, ""),
            "descricao": "",
            "ativo": True,
            "prioridade": i,
            "condicoes": conds,
            "excluir": excl,
        })
    return seed


_BOOKMARKS_CACHE = None


def carregar_bookmarks(force: bool = False) -> list:
    """Carrega as regras de marcadores do bookmarks.json (cria do seed se faltar)."""
    global _BOOKMARKS_CACHE
    if _BOOKMARKS_CACHE is not None and not force:
        return _BOOKMARKS_CACHE
    rules = None
    if BOOKMARKS_JSON.exists():
        try:
            rules = json.loads(BOOKMARKS_JSON.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("⚠️  bookmarks.json inválido (%s) — usando seed embutido.", e)
            rules = None
    if not rules:
        rules = _bookmarks_seed()
        try:
            BOOKMARKS_JSON.write_text(json.dumps(rules, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
            log.info("📓 bookmarks.json criado a partir do seed (%d marcadores).", len(rules))
        except Exception as e:
            log.warning("⚠️  Não consegui gravar bookmarks.json: %s", e)
    _BOOKMARKS_CACHE = rules
    return rules


def salvar_bookmarks(rules: list) -> None:
    """Salva as regras no bookmarks.json e invalida o cache."""
    global _BOOKMARKS_CACHE
    BOOKMARKS_JSON.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
    _BOOKMARKS_CACHE = rules


def _resolver_bookmark(c: str) -> "str | None":
    """Resolve o marcador (qid) para o cluster `c` (MAIÚSCULAS), por prioridade."""
    import re as _re

    def _tem(termo: str) -> bool:
        # Borda de palavra ANTES do termo: evita falso-positivo por substring
        # interna (ex.: 'PET' dentro de 'TAPETE'/'COMPETIÇÃO'/'REPETIR').
        # O sufixo continua livre, preservando o casamento por prefixo que os
        # sinônimos usam (ex.: 'FRALDA' → 'FRALDAS', 'SALGADINHO' → 'SALGADINHOS').
        return _re.search(rf"(?<![A-ZÀ-Ü0-9]){_re.escape(termo)}", c) is not None

    for rule in sorted(carregar_bookmarks(), key=lambda r: r.get("prioridade", 9999)):
        if not rule.get("ativo", True):
            continue
        if any(_tem(t) for t in rule.get("excluir", [])):
            continue
        for cond in rule.get("condicoes", []):
            if cond and all(any(_tem(syn) for syn in grupo) for grupo in cond):
                qid = rule.get("qid")
                if qid:
                    return qid
                break  # regra sem qid — tenta a próxima
    return None


async def listar_bookmarks_qlik(cookies: dict) -> list:
    """Conecta ao Qlik e retorna os bookmarks publicados [{qid, titulo}]. Para o app."""
    cliente = QlikEngineClient(cookies)
    try:
        if not await cliente.connect():
            return []
        if not await cliente.abrir_app():
            return []
        return await cliente.obter_bookmarks()
    except Exception as e:
        log.error("❌ Erro ao listar bookmarks do Qlik: %s", e)
        return []
    finally:
        try:
            await cliente.desconectar()
        except Exception:
            pass

# ─── Blacklist — números removidos de TODAS as bases antes do upload ──────────
# Para adicionar ou remover: edite a lista abaixo.
BLACKLIST: set[str] = {
    "92991224184",
    "92988381128",
    "92992648981",
    "92985650349",
    "92996090311",
}

NUMEROS_FIXOS = {
    "MANAUS": [
        "92991257669","92981709060","92995149248","92991530417",
        "92981081677","92984074948","92984298761","92993342626",
        "92981260083","31997738866","92984416279",
    ],
    "BOA VISTA": [
        "92995149248","92991530417","92981081677","92984074948",
        "92984298761","92993342626","92981260083","31997738866",
        "92984416279","92991175477",
    ],
    "PORTO VELHO": [
        "92995149248","92991530417","92981081677","92984074948",
        "92984298761","92993342626","92981260083","31997738866",
        "92984416279","92991833253",
    ],
    "PÁTIO GOURMET": [
        "92995149248","92991530417","92981081677","92984074948",
        "92984298761","92993342626","92981260083","31997738866",
        "92984416279","92981709060","92982010713","92984997568",
        "92981246340",
    ],
}


# ═══════════════════════════════════════════════════════════════════════════════
#  PARTE 1 — AUTENTICAÇÃO: capturar cookies do Chrome logado
# ═══════════════════════════════════════════════════════════════════════════════

async def _cms_screenshot(page, nome: str) -> None:
    """
    Salva um screenshot de debug do CMS numa pasta gravável e absoluta.
    NUNCA falha o agendamento: se não conseguir salvar (permissão, arquivo
    aberto, etc.), apenas registra um aviso e segue.
    """
    try:
        PASTA_SHOTS.mkdir(parents=True, exist_ok=True)
        destino = PASTA_SHOTS / nome
        await page.screenshot(path=str(destino), timeout=5_000)
        log.info("   📸 Screenshot: %s", destino)
    except Exception as e:
        log.warning("   ⚠️  Não foi possível salvar o screenshot '%s' — %s", nome, e)


async def _eh_login_qlik(page) -> bool:
    """Detecta se a página atual é a tela de login do Qlik Sense."""
    try:
        if "internal_forms_authentication" in (page.url or ""):
            return True
        return (await page.locator("input[type=password]").count()) > 0
    except Exception:
        return False


async def _fazer_login_qlik(page) -> bool:
    """
    Conclui o login na tela do Qlik. O Chrome normalmente já preenche
    usuário e senha (gerenciador de senhas), então basta clicar em
    'Fazer login'. Se os campos vierem vazios e houver QLIK_USER/QLIK_PASSWORD
    no ambiente, preenche antes de clicar.
    """
    log.info("   🔐 Tela de login do Qlik detectada — autenticando...")
    try:
        user_field = page.locator("input[type=text], input:not([type])").first
        pass_field = page.locator("input[type=password]").first

        # Preenche apenas se o Chrome NÃO tiver preenchido (campos vazios)
        try:
            uval = await user_field.input_value()
        except Exception:
            uval = "x"
        try:
            pval = await pass_field.input_value()
        except Exception:
            pval = "x"
        qlik_user = os.environ.get("QLIK_USER", "")
        qlik_pass = os.environ.get("QLIK_PASSWORD", "")
        if not uval and qlik_user:
            await user_field.fill(qlik_user)
        if not pval and qlik_pass:
            await pass_field.fill(qlik_pass)

        # Clica no botão de login (tenta vários seletores)
        clicou = False
        for sel in ('input[type="submit"]', 'button[type="submit"]',
                    'button:has-text("Fazer login")', 'text=Fazer login',
                    '#loginButton'):
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0:
                    await loc.click(timeout=5_000)
                    clicou = True
                    break
            except Exception:
                continue

        if not clicou:
            log.warning("   ⚠️  Não encontrei o botão 'Fazer login' — faça login manualmente nesta aba.")
            return False

        # Aguarda sair da tela de login (redirect para o hub)
        try:
            await page.wait_for_url(
                lambda u: "internal_forms_authentication" not in u, timeout=20_000)
        except Exception:
            await page.wait_for_timeout(4_000)

        ok = "internal_forms_authentication" not in (page.url or "")
        if ok:
            log.info("   ✅ Login no Qlik efetuado.")
            await page.wait_for_timeout(2_000)  # deixa os cookies assentarem
        else:
            log.warning("   ⚠️  Continua na tela de login — verifique usuário/senha salvos no Chrome.")
        return ok
    except Exception as e:
        log.error("   ❌ Falha ao logar no Qlik: %s", e)
        return False


async def capturar_cookies_do_chrome(porta: int = 9222, forcar_login: bool = False) -> dict:
    """
    Conecta ao Chrome em modo debug via CDP (Playwright) e extrai os cookies
    de sessão do Qlik. Não usa Selenium — evita conflitos de contexto após
    uso do Playwright no --agendar.

    Se ao abrir o hub cair na tela de login, clica em 'Fazer login'
    (credenciais já preenchidas pelo Chrome) antes de capturar os cookies.
    forcar_login=True → SEMPRE navega ao hub e refaz o login (usado para renovar
    a sessão quando o Qlik expira), mesmo que já existam cookies (que podem estar
    vencidos no servidor).
    Retorna um dicionário {nome: valor}.
    """
    from playwright.async_api import async_playwright

    log.info("🍪 Capturando cookies do Chrome (porta %d)%s...",
             porta, " [renovando login]" if forcar_login else "")

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.connect_over_cdp(
                f"http://127.0.0.1:{porta}", timeout=30_000
            )
        except Exception as e:
            log.error("❌ Chrome não encontrado na porta %d: %s", porta, e)
            return {}

        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()

        # Buscar cookies do domínio Qlik
        all_cookies = await ctx.cookies([QLIK_HTTPS])

        if forcar_login or not all_cookies:
            # Sem cookies OU renovação forçada — abrir aba, navegar ao hub.
            # Se cair no login (sessão vencida → redireciona), autentica e captura.
            page = await ctx.new_page()
            manter_aberta = False
            try:
                await page.goto(f"{QLIK_HTTPS}/hub",
                                wait_until="domcontentloaded", timeout=20_000)
                await page.wait_for_timeout(2_000)

                if await _eh_login_qlik(page):
                    logou = await _fazer_login_qlik(page)
                    if not logou:
                        # Mantém a aba aberta para o login manual do operador
                        manter_aberta = True

                all_cookies = await ctx.cookies([QLIK_HTTPS])
            finally:
                if not manter_aberta:
                    try:
                        await page.close()
                    except Exception:
                        pass

        cookies = {c["name"]: c["value"] for c in all_cookies}
        log.info("✅ %d cookie(s) capturado(s)", len(cookies))
        return cookies


def cookies_para_header(cookies: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


# ═══════════════════════════════════════════════════════════════════════════════
#  PARTE 2 — CLIENTE ENGINE API (WebSocket JSON-RPC)
# ═══════════════════════════════════════════════════════════════════════════════

class QlikSessionExpired(Exception):
    """Sinaliza que a sessão do Qlik expirou (servidor fechou a conexão — 1001)."""
    pass


class QlikEngineClient:
    """
    Cliente assíncrono para o Qlik Engine API.
    Gerencia a conexão WebSocket e o protocolo JSON-RPC do Qlik.
    """

    def __init__(self, cookies: dict, app_id: str = None):
        self.cookies = cookies
        self.ws = None
        self._handle_counter = 0
        self._request_id = 0
        self._app_handle = None
        # Permite apontar para outro app (ex.: BASE PRIMARIA da Hipátia). Sem
        # argumento, usa o app padrão do TALOS — comportamento inalterado.
        self.app_id = app_id or QLIK_APP_ID
        self.wss    = f"wss://{QLIK_HOST}/app/{self.app_id}"

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    async def connect(self):
        headers = {}
        if self.cookies:
            headers["Cookie"] = cookies_para_header(self.cookies)

        log.info("🔌 Conectando ao Qlik Engine API: %s", self.wss)
        try:
            self.ws = await websockets.connect(
                self.wss,
                additional_headers=headers,
                ping_interval=None,   # desabilita keepalive automático — evita timeout em operações longas
                ping_timeout=None,
                open_timeout=20,
            )
            # Mensagem de boas-vindas do Qlik (contém versão, etc.)
            resp = await asyncio.wait_for(self.ws.recv(), timeout=10)
            info = json.loads(resp)
            log.info("✅ Conectado! Versão Qlik: %s", info.get("params", {}).get("qVersion", {}).get("qComponentVersion", "?"))
            return True
        except Exception as e:
            log.error("❌ Falha na conexão WebSocket: %s", e)
            log.error("   Verifique com o suporte ZeusApp se a Engine API está habilitada.")
            return False

    async def _call(self, handle: int, method: str, params: dict = None) -> dict:
        """Envia uma chamada JSON-RPC e aguarda a resposta."""
        req_id = self._next_id()
        payload = {
            "jsonrpc": "2.0",
            "id":      req_id,
            "handle":  handle,
            "method":  method,
            "params":  params or {},
        }
        await self.ws.send(json.dumps(payload))

        # Aguardar resposta com o mesmo id
        # timeout=90s: algumas operações Qlik (GetField em datasets grandes) levam >30s
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=90)
            resp = json.loads(raw)
            if resp.get("id") == req_id:
                if "error" in resp:
                    raise RuntimeError(f"Engine API erro [{method}]: {resp['error']}")
                return resp.get("result", {})

    async def abrir_app(self) -> bool:
        """OpenDoc — abre o app e armazena o handle."""
        log.info("📂 Abrindo app: %s", self.app_id)
        try:
            result = await self._call(
                handle=-1,
                method="OpenDoc",
                params={"qDocName": self.app_id}
            )
            self._app_handle = result.get("qReturn", {}).get("qHandle")
            if self._app_handle:
                log.info("✅ App aberto — handle: %d", self._app_handle)
                return True
            log.error("❌ OpenDoc retornou sem handle: %s", result)
            return False
        except Exception as e:
            msg = str(e)
            if any(s in msg for s in ("1001", "going away", "1006")) or "ConnectionClosed" in type(e).__name__:
                log.warning("🔑 Qlik fechou a conexão (1001) — sessão expirada.")
                raise QlikSessionExpired(msg)
            log.error("❌ Erro ao abrir app: %s", e)
            return False

    async def abortar_modal(self, silencioso: bool = True) -> bool:
        """
        AbortModal — força saída de modo modal do app, caso esteja travado.

        O Qlik entra em "modo modal" quando seleções são feitas via filterpane
        (SelectListObjectValues no PAI com qPath do filho) e a sessão termina
        sem chamar EndSelections. Esse estado persiste por usuário no servidor,
        bloqueando ClearAll/SelectValues nas execuções seguintes com o erro
        6003 'Modal selection error'.

        Defensivo: chamado antes de ClearAll. Silencioso quando não há modal.
        """
        try:
            await self._call(self._app_handle, "AbortModal", {"qAccept": False})
            if not silencioso:
                log.info("🚪 Modal abortado")
            return True
        except Exception as e:
            if not silencioso:
                log.warning("⚠️  AbortModal ignorado: %s", e)
            return False

    async def limpar_selecoes(self) -> bool:
        """ClearAll — remove todas as seleções ativas."""
        # Defensiva: se o app estiver em modo modal, ClearAll falha com erro 6003.
        # AbortModal silencioso garante que o app está fora de modal antes do ClearAll.
        await self.abortar_modal(silencioso=True)
        try:
            # Qlik Engine API: ClearAll não aceita parâmetros em algumas versões
            await self._call(self._app_handle, "ClearAll", {})
            log.info("🧹 Seleções limpas")
            return True
        except Exception as e:
            log.warning("⚠️  Erro ao limpar seleções (ignorando): %s", e)
            return False

    async def _contar_base(self) -> int:
        """
        Conta rapidamente as linhas atuais de BASE DE NÚMEROS sem baixar os dados.
        Usa qHyperCube.qSize.qcy do layout do objeto.
        """
        try:
            obj_r = await self._call(
                self._app_handle, "GetObject", {"qId": QLIK_OBJ_BASE_ID}
            )
            obj_h = obj_r.get("qReturn", {}).get("qHandle")
            if not obj_h:
                return -1
            layout_r = await self._call(obj_h, "GetLayout", {})
            q_size = (layout_r.get("qLayout", {})
                               .get("qHyperCube", {})
                               .get("qSize", {}))
            return q_size.get("qcy", -1)
        except Exception as e:
            log.debug("_contar_base falhou: %s", e)
            return -1

    async def obter_bookmarks(self) -> list:
        """
        Retorna os bookmarks do app Qlik como lista de dicts {qid, titulo}.
        Usado pela interface (Buscar do Qlik). Mesma estratégia do listar_bookmarks.
        """
        items = []
        try:
            r_create = await self._call(
                self._app_handle, "CreateSessionObject",
                {"qProp": {"qInfo": {"qId": "talos_bkm_list2", "qType": "BookmarkList"},
                           "qBookmarkListDef": {"qType": "bookmark",
                               "qData": {"title": "/qMetaDef/title",
                                         "description": "/qMetaDef/description"}}}})
            h = r_create.get("qReturn", {}).get("qHandle")
            if h:
                r_layout = await self._call(h, "GetLayout", {})
                items = r_layout.get("qLayout", {}).get("qBookmarkList", {}).get("qItems", [])
            if not items:
                for qtypes in [["bookmark"], ["bookmark", "published_bookmark"], []]:
                    r_bkm = await self._call(self._app_handle, "GetBookmarks",
                        {"qOptions": {"qTypes": qtypes, "qIncludePatches": False, "qIncludeObjectDef": True}})
                    items = r_bkm.get("qBookmarkList", [])
                    if items:
                        break
        except Exception as e:
            log.error("❌ Erro ao obter bookmarks: %s", e)
            return []

        def _titulo(b):
            return (b.get("qData", {}).get("title", "") or b.get("qMeta", {}).get("title", "")
                    or b.get("qInfo", {}).get("qId", "(sem título)"))
        out = [{"qid": b.get("qInfo", {}).get("qId", ""), "titulo": _titulo(b)} for b in items]
        out = [b for b in out if b["qid"]]
        out.sort(key=lambda b: b["titulo"].upper())
        return out

    async def listar_bookmarks(self) -> None:
        """
        Lista todos os bookmarks (marcadores) do app Qlik com nome e ID.
        Use --bookmarks para montar o dicionário BOOKMARKS_PRODUTO no código.

        Tenta duas estratégias:
          1. GetBookmarks com qTypes=["bookmark"]
          2. GetObjects  com qTypes=["bookmark"]  (fallback)
        """
        log.info("📚 Buscando bookmarks do app via session object...")

        # ── Estratégia principal: CreateSessionObject com qBookmarkListDef ────
        # É a forma mais confiável para bookmarks publicados no Engine API.
        r_create = await self._call(
            self._app_handle,
            "CreateSessionObject",
            {
                "qProp": {
                    "qInfo": {"qId": "talos_bkm_list", "qType": "BookmarkList"},
                    "qBookmarkListDef": {
                        "qType": "bookmark",
                        "qData": {
                            "title":       "/qMetaDef/title",
                            "description": "/qMetaDef/description",
                        }
                    }
                }
            }
        )
        bkm_handle = r_create.get("qReturn", {}).get("qHandle")
        if not bkm_handle:
            log.error("Não foi possível criar session object de bookmarks. Resposta: %s", r_create)
            return

        r_layout = await self._call(bkm_handle, "GetLayout", {})
        items = r_layout.get("qLayout", {}).get("qBookmarkList", {}).get("qItems", [])

        # ── Fallback: GetBookmarks direto ─────────────────────────────────────
        if not items:
            log.info("Session object vazio — tentando GetBookmarks direto...")
            for qtypes in [["bookmark"], ["bookmark", "published_bookmark"], []]:
                r_bkm = await self._call(
                    self._app_handle,
                    "GetBookmarks",
                    {"qOptions": {"qTypes": qtypes, "qIncludePatches": False, "qIncludeObjectDef": True}}
                )
                items = r_bkm.get("qBookmarkList", [])
                log.debug("GetBookmarks(qTypes=%s) → %d item(s) | keys: %s", qtypes, len(items), list(r_bkm.keys()))
                if items:
                    break

        if not items:
            log.warning("⚠️  Nenhum bookmark encontrado.")
            log.warning("    Raw layout keys: %s", list(r_layout.get("qLayout", {}).keys()))
            log.warning("    Se os marcadores são pessoais, publique-os no hub do Qlik antes de rodar.")
            return

        # ── Exibição ──────────────────────────────────────────────────────────
        def _titulo(b):
            return (b.get("qData",  {}).get("title", "")
                    or b.get("qMeta",  {}).get("title", "")
                    or b.get("qInfo",  {}).get("qId",   "(sem título)"))

        def _id(b):
            return b.get("qInfo", {}).get("qId", "???")

        talos_bkm  = [b for b in items if _titulo(b).upper().startswith("TALOS_")]
        outros_bkm = [b for b in items if b not in talos_bkm]

        log.info("\n%s", "═" * 65)
        log.info("  BOOKMARKS TALOS (%d encontrados)", len(talos_bkm))
        log.info("%s", "─" * 65)
        for bkm in sorted(talos_bkm, key=_titulo):
            log.info("  %-42s  ID: %s", _titulo(bkm), _id(bkm))

        if outros_bkm:
            log.info("\n%s", "─" * 65)
            log.info("  OUTROS BOOKMARKS (%d)", len(outros_bkm))
            log.info("%s", "─" * 65)
            for bkm in sorted(outros_bkm, key=_titulo):
                log.info("  %-42s  ID: %s", _titulo(bkm), _id(bkm))

        log.info("%s", "═" * 65)
        log.info("Total: %d bookmark(s) encontrado(s).", len(items))

    async def testar_filtro_data(self) -> None:
        """
        Diagnóstico: verifica se filtros de data afetam BASE DE NÚMEROS.
        Compara o volume antes e depois de selecionar Ano Mov e Mes Mov.
        Objetivo: distinguir problema de MECANISMO de seleção de problema
        de DATA MODEL (campo não associado à tabela BASE).
        """
        log.info("🧪 ═══ DIAGNÓSTICO: Filtro de Data vs BASE DE NÚMEROS ═══")

        # Baseline: sem filtros
        await self.limpar_selecoes()
        vol_base = await self._contar_base()
        log.info("  📊 Sem filtros            → BASE = %d", vol_base)

        # Teste 1: só Ano Mov=2026
        await self.limpar_selecoes()
        fh_r = await self._call(self._app_handle, "GetField", {"qFieldName": "Ano Mov"})
        fh   = fh_r.get("qReturn", {}).get("qHandle")
        if fh:
            await self._call(fh, "SelectValues", {
                "qFieldValues": [{"qText": "2026", "qIsNumeric": True, "qNumber": 2026}],
                "qToggleMode":  False, "qSoftLock": False,
            })
        vol_ano = await self._contar_base()
        log.info("  📊 Apenas Ano Mov=2026    → BASE = %d  (Δ %+d)", vol_ano, vol_ano - vol_base)

        # Teste 2: só Mes Mov=jan,fev,mar,abr
        await self.limpar_selecoes()
        fm_r = await self._call(self._app_handle, "GetField", {"qFieldName": "Mes Mov"})
        fm   = fm_r.get("qReturn", {}).get("qHandle")
        if fm:
            await self._call(fm, "SelectValues", {
                "qFieldValues": [
                    {"qText": "jan", "qIsNumeric": False},
                    {"qText": "fev", "qIsNumeric": False},
                    {"qText": "mar", "qIsNumeric": False},
                    {"qText": "abr", "qIsNumeric": False},
                ],
                "qToggleMode":  False, "qSoftLock": False,
            })
        vol_mes = await self._contar_base()
        log.info("  📊 Apenas Mes Mov=jan-abr → BASE = %d  (Δ %+d)", vol_mes, vol_mes - vol_base)

        # Teste 3: Ano + Mes combinados
        await self.limpar_selecoes()
        if fh:
            await self._call(fh, "SelectValues", {
                "qFieldValues": [{"qText": "2026", "qIsNumeric": True, "qNumber": 2026}],
                "qToggleMode":  False, "qSoftLock": False,
            })
        if fm:
            await self._call(fm, "SelectValues", {
                "qFieldValues": [
                    {"qText": "jan", "qIsNumeric": False},
                    {"qText": "fev", "qIsNumeric": False},
                    {"qText": "mar", "qIsNumeric": False},
                    {"qText": "abr", "qIsNumeric": False},
                ],
                "qToggleMode":  False, "qSoftLock": False,
            })
        vol_ambos = await self._contar_base()
        log.info("  📊 Ano 2026 + Mes jan-abr → BASE = %d  (Δ %+d)",
                 vol_ambos, vol_ambos - vol_base)

        # Conclusão
        # Teste 4: Data Mov (datas de jan-abr 2026 individualmente)
        await self.limpar_selecoes()
        datas_26 = await self._debug_campo_valores("Data Mov", n_linhas=1300)
        datas_jan_abr = [
            {"qText": d["qText"], "qIsNumeric": True, "qNumber": d["qNum"]}
            for d in datas_26
            if d.get("qNum") and _qlik_serial_to_date(d["qNum"]) is not None
            and (_qlik_serial_to_date(d["qNum"]).year == 2026
                 and _qlik_serial_to_date(d["qNum"]).month in (1, 2, 3, 4))
        ]
        vol_data_mov = vol_base  # fallback se não houver datas
        if datas_jan_abr:
            fd_r = await self._call(self._app_handle, "GetField", {"qFieldName": "Data Mov"})
            fd_h = fd_r.get("qReturn", {}).get("qHandle")
            if fd_h:
                await self._call(fd_h, "SelectValues", {
                    "qFieldValues": datas_jan_abr,
                    "qToggleMode": False, "qSoftLock": False,
                })
            vol_data_mov = await self._contar_base()
        log.info("  📊 Data Mov=jan-abr 2026 (%d datas) → BASE = %d  (Δ %+d)",
                 len(datas_jan_abr), vol_data_mov, vol_data_mov - vol_base)

        todos_iguais = (vol_base == vol_ano == vol_mes == vol_ambos)
        log.info("  " + "═" * 55)
        log.info("  📊 Resumo:")
        log.info("     Sem filtros:             %d", vol_base)
        log.info("     Ano Mov=2026:            %d (Δ %+d)", vol_ano,  vol_ano  - vol_base)
        log.info("     Mes Mov=jan-abr:         %d (Δ %+d)", vol_mes,  vol_mes  - vol_base)
        log.info("     Ano+Mes:                 %d (Δ %+d)", vol_ambos,vol_ambos- vol_base)
        log.info("     Data Mov=jan-abr 2026:   %d (Δ %+d)", vol_data_mov,
                 vol_data_mov - vol_base)
        log.info("  " + "═" * 55)
        if todos_iguais:
            log.warning(
                "  ❌ CONCLUSÃO: Filtro de data NÃO afeta BASE DE NÚMEROS.\n"
                "  → O campo de data NÃO está associado à tabela BASE no\n"
                "    modelo de dados do Qlik. Selecionar Ano/Mês é inócuo.\n"
                "  → Solução: identificar o campo que CONECTA datas à BASE,\n"
                "    ou usar set analysis no HyperCube da extração."
            )
        else:
            log.info(
                "  ✅ CONCLUSÃO: Filtro de data AFETA BASE DE NÚMEROS!\n"
                "  → Os campos que funcionam: veja Δ acima.\n"
                "  → Use os campos com Δ ≠ 0 no filtro."
            )
        await self.limpar_selecoes()
        log.info("🧪 ═══ FIM DO DIAGNÓSTICO ═══")

    async def selecionar_valores(self, campo: str, valores: list,
                                 tentativas: int = 3, espera: float = 5.0) -> bool:
        """
        SelectListObjectValues alternativo: usa GetField + SelectValues.
        Seleciona valores numa dimensão pelo nome exato.

        Estratégia de tipo:
          • Campos numéricos confirmados via diagnóstico → qIsNumeric: True + qNumber hardcoded.
            São os únicos onde qIsNumeric: False falha silenciosamente no Qlik.
          • Todos os demais → qIsNumeric: False com qText (comportamento padrão estável).

        Campos numéricos conhecidos (confirmados via --churn / --grau):
          Churn Cli Rede:         {'Risco de Perda': 3, 'Alto Risco de Perda': 4}
          Grau Fidelidade Cli Rede: ver GRAU_QNUM

        Retry automático: até `tentativas` vezes com `espera` segundos entre cada uma.
        """
        # ── mapa de qNums confirmados por diagnóstico ─────────────────────────
        CAMPOS_NUMERICOS: dict[str, dict] = {
            "Churn Cli Rede": {
                # qNums confirmados via --churn em 2026-05-07
                "Novo":                0,
                "Recorrente":          1,
                "Recuperado":          2,
                "Risco de Perda":      3,
                "Alto Risco de Perda": 4,
                "Perdido":             5,
            },
            "Grau Fidelidade Cli Rede": GRAU_QNUM,
        }

        log.info("    🔽 Campo '%s': %s", campo, valores)
        for tentativa in range(1, tentativas + 1):
            try:
                result = await self._call(
                    self._app_handle, "GetField", {"qFieldName": campo}
                )
                field_handle = result.get("qReturn", {}).get("qHandle")
                if not field_handle:
                    log.warning("    ⚠️  Campo '%s' não encontrado no modelo", campo)
                    return False

                # Monta qFieldValues com o tipo correto
                mapa_num = CAMPOS_NUMERICOS.get(campo, {})
                q_field_values = []
                for v in valores:
                    if v in mapa_num:
                        q_field_values.append({
                            "qText":      v,
                            "qIsNumeric": True,
                            "qNumber":    mapa_num[v],
                        })
                    else:
                        q_field_values.append({"qText": v, "qIsNumeric": False})

                sel_result = await self._call(
                    field_handle,
                    "SelectValues",
                    {
                        "qFieldValues": q_field_values,
                        "qToggleMode":  False,
                        "qSoftLock":    False,
                    }
                )
                if not sel_result.get("qReturn", True):
                    log.warning(
                        "    ⚠️  Nenhum valor correspondente em '%s' via SelectValues: %s",
                        campo, valores
                    )
                    return False
                log.info("    ✅ '%s' selecionado em '%s'", valores, campo)
                return True
            except Exception as e:
                if tentativa < tentativas:
                    log.warning(
                        "    ⚠️  Tentativa %d/%d falhou em '%s'. Aguardando %.0fs... (%s)",
                        tentativa, tentativas, campo, espera, e
                    )
                    await asyncio.sleep(espera)
                else:
                    log.warning(
                        "    ❌ Todas as %d tentativas falharam em '%s': %s",
                        tentativas, campo, e
                    )
                    return False

    async def selecionar_alternativa(self, campo: str) -> bool:
        """SelectAlternative — equivalente ao 'Selecionar Alternativa' do UI."""
        log.info("    🔄 SelectAlternative em '%s'", campo)
        try:
            result = await self._call(
                self._app_handle,
                "GetField",
                {"qFieldName": campo}
            )
            field_handle = result.get("qReturn", {}).get("qHandle")
            if not field_handle:
                return False
            await self._call(field_handle, "SelectAlternative", {"qSoftLock": False})
            log.info("    ✅ SelectAlternative aplicado em '%s'", campo)
            return True
        except Exception as e:
            log.warning("    ⚠️  Erro SelectAlternative '%s': %s", campo, e)
            return False

    async def listar_objetos_app(self):
        """
        Lista TODOS os objetos do app com título, tipo e ID.
        Percorre as sheets e seus filhos para encontrar a tabela certa.
        Use com --objetos para diagnóstico.
        """
        log.info("🗂️  Listando todos os objetos do app...")

        # 1. Obter todas as sheets
        result = await self._call(
            self._app_handle,
            "GetObjects",
            {"qOptions": {"qTypes": ["sheet"], "qIncludeSessionObjects": False}}
        )
        sheets = result.get("qList", [])
        log.info("   %d sheet(s) encontrada(s)", len(sheets))

        for sheet in sheets:
            sheet_id   = sheet.get("qInfo", {}).get("qId", "?")
            sheet_meta = sheet.get("qMeta", {})
            sheet_titulo = sheet_meta.get("qTitle", "") or sheet_meta.get("title", "")
            log.info("   📄 Sheet: '%s' (id: %s)", sheet_titulo, sheet_id)

            try:
                obj_result  = await self._call(self._app_handle, "GetObject", {"qId": sheet_id})
                obj_handle  = obj_result.get("qReturn", {}).get("qHandle")
                if not obj_handle:
                    continue
                layout      = await self._call(obj_handle, "GetLayout", {})
                filhos      = (layout.get("qLayout", {})
                                     .get("qChildList", {})
                                     .get("qItems", []))
                for filho in filhos:
                    f_id    = filho.get("qInfo", {}).get("qId", "?")
                    f_tipo  = filho.get("qInfo", {}).get("qType", "?")
                    f_titulo= (filho.get("qMeta", {}).get("qTitle", "")
                               or filho.get("qData", {}).get("title", "")
                               or filho.get("qData", {}).get("qTitle", ""))
                    log.info("      — '%s' | tipo: %-25s | id: %s", f_titulo, f_tipo, f_id)
            except Exception as e:
                log.warning("      ⚠️  Erro ao expandir sheet '%s': %s", sheet_titulo, e)

    async def dump_objetos_completo(self, arquivo_saida: str = None):
        """
        Dump COMPLETO de todos os objetos do app — dimensões, campos, medidas,
        propriedades internas. Salva em arquivo .txt para análise offline.

        Objetivo: identificar o ID e estrutura interna dos objetos de filtro
        que contêm campos de data (Ano, Mês, Mes Ano Mov, Data, Dia).

        Use com --dump para diagnóstico total.
        """
        import io

        # ── destino do output ─────────────────────────────────────────────
        if not arquivo_saida:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            arquivo_saida = str(Path(__file__).parent / f"qlik_dump_{ts}.txt")

        linhas: list[str] = []

        def w(txt=""):
            linhas.append(txt)
            print(txt)  # também imprime no console em tempo real

        def extrair_dims(layout_data: dict) -> list[str]:
            """Extrai nomes de campos/expressões das dimensões de qualquer objeto."""
            resultado = []
            qLayout = layout_data.get("qLayout", layout_data)

            # HyperCube
            hc = qLayout.get("qHyperCube", {})
            for dim in hc.get("qDimensionInfo", []):
                for fd in dim.get("qGroupFieldDefs", []):
                    resultado.append(f"[HyperCube dim] {fd}")
                fallback = dim.get("qFallbackTitle", "")
                if fallback and not resultado:
                    resultado.append(f"[HyperCube dim fallback] {fallback}")

            # ListObject
            lo = qLayout.get("qListObject", {})
            di = lo.get("qDimensionInfo", {})
            if di:
                for fd in di.get("qGroupFieldDefs", []):
                    resultado.append(f"[ListObject field] {fd}")
                ft = di.get("qFallbackTitle", "")
                if ft:
                    resultado.append(f"[ListObject title] {ft}")
                # Campo direto
                fc = di.get("qField", "")
                if fc:
                    resultado.append(f"[ListObject qField] {fc}")

            # FilterPane — Qlik Sense
            fp = qLayout.get("qFilterPane", qLayout.get("filterPane", {}))
            for col in fp.get("qColumns", fp.get("columns", [])):
                fd = col.get("qFallbackTitle", col.get("title", ""))
                if fd:
                    resultado.append(f"[FilterPane col] {fd}")
                dim_def = col.get("qListObject", {}).get("qDimensionInfo", {})
                for f in dim_def.get("qGroupFieldDefs", []):
                    resultado.append(f"[FilterPane field] {f}")
                direct = dim_def.get("qField", "")
                if direct:
                    resultado.append(f"[FilterPane qField] {direct}")

            # Propriedades — qListObjectDef (prop level, não layout)
            qProp = layout_data.get("qProp", {})
            lod = qProp.get("qListObjectDef", {})
            if lod.get("qField"):
                resultado.append(f"[Prop ListObjectDef] {lod['qField']}")
            for expr in lod.get("qDef", {}).get("qFieldDefs", []):
                resultado.append(f"[Prop ListObjectDef expr] {expr}")

            # Dimensões inline em qProp
            for dim in qProp.get("qHyperCubeDef", {}).get("qDimensions", []):
                for fd in dim.get("qDef", {}).get("qFieldDefs", []):
                    resultado.append(f"[Prop HyperCube dim] {fd}")

            return resultado

        def extrair_propriedades_raw(obj_layout: dict) -> dict:
            """Pega os campos mais úteis para identificação do objeto."""
            qLayout = obj_layout.get("qLayout", {})
            info    = obj_layout.get("qInfo", qLayout.get("qInfo", {}))
            meta    = obj_layout.get("qMeta", qLayout.get("qMeta", {}))
            return {
                "tipo":   info.get("qType", qLayout.get("qInfo", {}).get("qType", "?")),
                "titulo": (meta.get("qTitle", "") or meta.get("title", "")
                           or qLayout.get("title", "") or qLayout.get("qTitle", "")),
                "chaves_layout": list(qLayout.keys()),
            }

        w("=" * 80)
        w("  TALOS — DUMP COMPLETO DE OBJETOS QLIK")
        w(f"  App: {QLIK_APP_ID}")
        w(f"  Data: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        w("=" * 80)

        # 1. Sheets
        sheets_r = await self._call(
            self._app_handle, "GetObjects",
            {"qOptions": {"qTypes": ["sheet"], "qIncludeSessionObjects": False}}
        )
        sheets = sheets_r.get("qList", [])
        w(f"\n{'─'*60}")
        w(f"  TOTAL DE SHEETS: {len(sheets)}")
        w(f"{'─'*60}")

        for si, sheet in enumerate(sheets, 1):
            sheet_id     = sheet.get("qInfo", {}).get("qId", "?")
            sheet_titulo = (sheet.get("qMeta", {}).get("qTitle", "")
                            or sheet.get("qMeta", {}).get("title", ""))
            w(f"\n{'═'*70}")
            w(f"  [{si}] SHEET: \"{sheet_titulo}\"")
            w(f"       ID: {sheet_id}")
            w(f"{'═'*70}")

            try:
                sh_r  = await self._call(self._app_handle, "GetObject", {"qId": sheet_id})
                sh_h  = sh_r.get("qReturn", {}).get("qHandle")
                if not sh_h:
                    w("       ⚠️  handle não obtido")
                    continue

                sh_lay = await self._call(sh_h, "GetLayout", {})
                filhos = (sh_lay.get("qLayout", {})
                                .get("qChildList", {})
                                .get("qItems", []))
                w(f"  {len(filhos)} objeto(s) na sheet\n")

                for fi, filho in enumerate(filhos, 1):
                    f_id   = filho.get("qInfo", {}).get("qId", "?")
                    f_tipo = filho.get("qInfo", {}).get("qType", "?")
                    f_tit  = (filho.get("qMeta", {}).get("qTitle", "")
                              or filho.get("qData", {}).get("title", "")
                              or filho.get("qData", {}).get("qTitle", "")
                              or filho.get("qMeta", {}).get("title", ""))

                    w(f"  ┌─ [{fi:02d}] \"{f_tit}\"")
                    w(f"  │    tipo : {f_tipo}")
                    w(f"  │    id   : {f_id}")

                    # Buscar layout completo do objeto filho
                    try:
                        fo_r = await self._call(self._app_handle, "GetObject", {"qId": f_id})
                        fo_h = fo_r.get("qReturn", {}).get("qHandle")
                        if not fo_h:
                            w("  │    ⚠️  handle não obtido")
                            w("  └─")
                            continue

                        fo_lay = await self._call(fo_h, "GetLayout", {})

                        # Propriedades básicas
                        props = extrair_propriedades_raw(fo_lay)
                        chaves = props["chaves_layout"]
                        w(f"  │    chaves qLayout: {chaves}")

                        # Dimensões / campos
                        dims = extrair_dims(fo_lay)
                        if dims:
                            w(f"  │    campos/dimensões encontrados:")
                            for d in dims:
                                w(f"  │      • {d}")
                        else:
                            w(f"  │    (sem dimensões detectadas nas chaves padrão)")

                        # ── Dump raw de sub-estruturas relevantes ──────────
                        qlay = fo_lay.get("qLayout", {})

                        # ListObject interno
                        for chave in ["qListObject", "listObject"]:
                            lo_raw = qlay.get(chave, {})
                            if lo_raw:
                                di_raw = lo_raw.get("qDimensionInfo", {})
                                w(f"  │    [{chave}].qDimensionInfo keys: "
                                  f"{list(di_raw.keys()) if di_raw else '(vazio)'}")
                                w(f"  │    [{chave}].qDimensionInfo.qGroupFieldDefs: "
                                  f"{di_raw.get('qGroupFieldDefs', [])}")
                                w(f"  │    [{chave}].qDimensionInfo.qFallbackTitle: "
                                  f"{di_raw.get('qFallbackTitle', '')}")
                                w(f"  │    [{chave}].qDimensionInfo.qField: "
                                  f"{di_raw.get('qField', '')}")
                                sc = lo_raw.get("qDimensionInfo", {}).get("qStateCounts", {})
                                w(f"  │    [{chave}] qStateCounts (S/O/A/X): "
                                  f"S={sc.get('qSelected',0)} O={sc.get('qOption',0)} "
                                  f"A={sc.get('qAlternative',0)} X={sc.get('qExcluded',0)}")

                        # FilterPane
                        for chave in ["qFilterPane", "filterPane"]:
                            fp_raw = qlay.get(chave, {})
                            if fp_raw:
                                cols = fp_raw.get("qColumns", fp_raw.get("columns", []))
                                w(f"  │    [{chave}]: {len(cols)} coluna(s)")
                                for ci, col in enumerate(cols, 1):
                                    col_tit = col.get("qFallbackTitle", col.get("title", "?"))
                                    col_lo  = col.get("qListObject", {})
                                    col_di  = col_lo.get("qDimensionInfo", {})
                                    col_gfd = col_di.get("qGroupFieldDefs", [])
                                    col_ft  = col_di.get("qFallbackTitle", "")
                                    col_qf  = col_di.get("qField", "")
                                    sc2 = col_di.get("qStateCounts", {})
                                    w(f"  │      [{ci}] título='{col_tit}' "
                                      f"qField='{col_qf}' "
                                      f"groupFieldDefs={col_gfd} "
                                      f"fallback='{col_ft}' "
                                      f"S={sc2.get('qSelected',0)}")

                        # HyperCube tamanho
                        hc_raw = qlay.get("qHyperCube", {})
                        if hc_raw:
                            sz = hc_raw.get("qSize", {})
                            w(f"  │    [qHyperCube] size: {sz.get('qcy',0)} linhas × "
                              f"{sz.get('qcx',0)} colunas")

                        # ── Filhos do filterpane (qChildList dentro do objeto) ──
                        # Filterpanes do Qlik Sense armazenam cada caixa de filtro
                        # como um objeto filho separado. Precisamos descer mais um
                        # nível para ver qual campo cada caixa referencia.
                        if f_tipo == "filterpane":
                            fp_filhos = (qlay.get("qChildList", {})
                                             .get("qItems", []))
                            if fp_filhos:
                                w(f"  │    ▼ FILHOS DO FILTERPANE ({len(fp_filhos)} itens):")
                                for fpi, fp_filho in enumerate(fp_filhos, 1):
                                    fp_f_id   = fp_filho.get("qInfo", {}).get("qId", "?")
                                    fp_f_tipo = fp_filho.get("qInfo", {}).get("qType", "?")
                                    fp_f_tit  = (fp_filho.get("qMeta", {}).get("qTitle", "")
                                                 or fp_filho.get("qData", {}).get("title", "")
                                                 or "")
                                    w(f"  │      [{fpi}] '{fp_f_tit}' tipo={fp_f_tipo} id={fp_f_id}")
                                    try:
                                        fp_fo_r = await self._call(
                                            self._app_handle, "GetObject", {"qId": fp_f_id}
                                        )
                                        fp_fo_h = fp_fo_r.get("qReturn", {}).get("qHandle")
                                        if not fp_fo_h:
                                            w(f"  │          ⚠️  handle não obtido")
                                            continue
                                        fp_fo_lay = await self._call(fp_fo_h, "GetLayout", {})
                                        fp_qlay   = fp_fo_lay.get("qLayout", {})
                                        fp_chaves = list(fp_qlay.keys())
                                        w(f"  │          chaves: {fp_chaves}")

                                        # ListObject dentro do filho do filterpane
                                        for lk in ["qListObject", "listObject"]:
                                            lo = fp_qlay.get(lk, {})
                                            if lo:
                                                di = lo.get("qDimensionInfo", {})
                                                gfd = di.get("qGroupFieldDefs", [])
                                                ft  = di.get("qFallbackTitle", "")
                                                qf  = di.get("qField", "")
                                                sc  = di.get("qStateCounts", {})
                                                w(f"  │          [{lk}] qField='{qf}' "
                                                  f"groupFieldDefs={gfd} "
                                                  f"fallbackTitle='{ft}' "
                                                  f"S={sc.get('qSelected',0)} "
                                                  f"O={sc.get('qOption',0)}")

                                        # Chaves internas do filho
                                        dims_filho = extrair_dims(fp_fo_lay)
                                        for d in dims_filho:
                                            w(f"  │          dim: {d}")

                                    except Exception as efp:
                                        w(f"  │          ⚠️  erro: {efp}")
                            else:
                                w(f"  │    (filterpane sem qChildList.qItems no layout)")

                    except Exception as ef:
                        w(f"  │    ⚠️  erro ao expandir objeto: {ef}")

                    w("  └─")

            except Exception as es:
                w(f"  ⚠️  Erro ao processar sheet '{sheet_titulo}': {es}")

        # 2. Campos do app (lista completa)
        w(f"\n{'═'*70}")
        w("  CAMPOS DO APP (GetFieldDescription para campos relevantes de data)")
        w(f"{'═'*70}")
        campos_data = [
            # Candidatos originais
            "Mes Ano Mov", "Ano", "Mês", "Mes", "Data", "Dia",
            "MES", "ANO", "DIA", "DATA", "DataVenda", "DataMovimento",
            "Mês Ano", "MesAno", "AnoMes",
            # Descobertos no dump via HyperCube dimensions de outras sheets
            "Mes Mov", "Ano Mov", "Mes Ano", "Dia Mov", "Data Mov",
            "MES MOV", "ANO MOV",
            # Variações com underscore
            "Mes_Mov", "Ano_Mov", "Mes_Ano_Mov",
        ]
        for c in campos_data:
            try:
                r = await self._call(self._app_handle, "GetField", {"qFieldName": c})
                h = r.get("qReturn", {}).get("qHandle")
                if h:
                    w(f"  ✅  '{c}' — handle={h} (campo existe no modelo)")
                else:
                    w(f"  ❌  '{c}' — não encontrado")
            except Exception as ec:
                w(f"  ⚠️  '{c}' — erro: {ec}")

        w(f"\n{'='*80}")
        w("  FIM DO DUMP")
        w(f"{'='*80}\n")

        # Salvar arquivo
        try:
            Path(arquivo_saida).parent.mkdir(parents=True, exist_ok=True)
            with open(arquivo_saida, "w", encoding="utf-8") as f:
                f.write("\n".join(linhas))
            log.info("💾 Dump salvo em: %s", arquivo_saida)
        except Exception as e:
            log.warning("⚠️  Não foi possível salvar o dump: %s", e)

    async def obter_dados_tabela(self, obj_id: str = QLIK_OBJ_BASE_ID) -> pd.DataFrame:
        """
        Extrai dados do objeto 'Base de Números' usando o ID fixo confirmado:
            QLIK_OBJ_BASE_ID = 0787fc61-c6b2-4c91-999c-80d3d3844c5e
        Sheet: 'BASE DE NÚMEROS PARA DISPARO' (bf453004-...)
        Usa paginação automática de 5000 linhas por vez.
        """
        log.info("📊 Extraindo tabela Base de Números (id: %s)...", obj_id)
        try:
            # Passo 1: obter handle direto pelo ID
            obj_result = await self._call(self._app_handle, "GetObject", {"qId": obj_id})
            obj_handle = obj_result.get("qReturn", {}).get("qHandle")
            if not obj_handle:
                log.error("   ❌ Não foi possível obter handle do objeto '%s'", obj_id)
                return pd.DataFrame()
            log.info("   ✅ Handle obtido: %d", obj_handle)

            # Passo 2: GetLayout para descobrir dimensões reais
            layout  = await self._call(obj_handle, "GetLayout", {})
            qLayout = layout.get("qLayout", {})
            hc      = qLayout.get("qHyperCube", {})
            n_rows  = hc.get("qSize", {}).get("qcy", 0)
            n_cols  = hc.get("qSize", {}).get("qcx", 1)
            log.info("   Dimensões: %d linhas × %d colunas", n_rows, n_cols)

            if n_rows == 0:
                log.warning("   ⚠️  Tabela vazia (0 linhas) — verifique se os filtros retornam dados")
                return pd.DataFrame()

            # Passo 3: paginação — máx 5000 linhas por chamada
            PAGE_SIZE    = 5000
            todas_linhas = []
            offset       = 0

            while offset < n_rows:
                altura = min(PAGE_SIZE, n_rows - offset)
                result = await self._call(
                    obj_handle,
                    "GetHyperCubeData",
                    {
                        "qPath": "/qHyperCubeDef",
                        "qPages": [{"qLeft": 0, "qTop": offset,
                                    "qWidth": n_cols, "qHeight": altura}]
                    }
                )
                pages = result.get("qDataPages", [])
                if not pages:
                    break
                rows = pages[0].get("qMatrix", [])
                if not rows:
                    break
                todas_linhas.extend(rows)
                offset += len(rows)
                log.info("   📥 %d/%d linhas lidas...", offset, n_rows)

            if not todas_linhas:
                log.warning("   Nenhuma linha retornada pelo hypercube")
                return pd.DataFrame()

            data = [[cell.get("qText", "") for cell in row] for row in todas_linhas]
            df   = pd.DataFrame(data)
            log.info("   ✅ %d linha(s) extraída(s)", len(df))
            return df

        except Exception as e:
            log.error("❌ Erro ao extrair tabela: %s", e)
            return pd.DataFrame()

    async def listar_campos(self):
        """Lista todos os campos/dimensões disponíveis no app (para diagnóstico)."""
        log.info("📋 Listando campos disponíveis no app...")
        try:
            result = await self._call(
                self._app_handle,
                "GetTablesAndKeys",
                {"qWindowSize": {"qcx": 0, "qcy": 0}, "qNullSize": {"qcx": 0, "qcy": 0},
                 "qCellHeight": 0, "qSyntheticMode": False, "qIncludeSysVars": False}
            )
            tabelas = result.get("qtr", [])
            log.info("   %d tabela(s) no modelo de dados:", len(tabelas))
            for t in tabelas:
                log.info("   📁 %s (%d campos)", t.get("qName","?"), len(t.get("qFields",[])))
                for f in t.get("qFields", []):
                    log.info("      — %s", f.get("qName","?"))
        except Exception as e:
            # Fallback: listar por GetFieldList
            try:
                result2 = await self._call(self._app_handle, "GetFieldList", {})
                campos = result2.get("qFieldList", {}).get("qItems", [])
                log.info("   %d campo(s) via GetFieldList:", len(campos))
                for c in campos:
                    log.info("   — %s", c.get("qName","?"))
            except Exception as e2:
                log.error("Erro ao listar campos: %s / %s", e, e2)

    async def obter_volume_atual(self) -> "int | None":
        """
        Consulta o número de linhas atual na tabela Base de Números.
        Usa GetObject+GetLayout sobre QLIK_OBJ_BASE_ID (objeto de aba fixo).
        O sleep inicial garante que o engine Qlik concluiu o recálculo
        após a última seleção — especialmente importante em cenários com
        SelectAlternative ativo, onde o recálculo pode demorar mais.
        """
        try:
            await asyncio.sleep(1.0)  # aguarda estabilização do engine após seleção
            obj_result = await self._call(self._app_handle, "GetObject", {"qId": QLIK_OBJ_BASE_ID})
            obj_handle = obj_result.get("qReturn", {}).get("qHandle")
            if not obj_handle:
                return None
            layout = await self._call(obj_handle, "GetLayout", {})
            hc = layout.get("qLayout", {}).get("qHyperCube", {})
            return hc.get("qSize", {}).get("qcy", 0)
        except Exception as e:
            # None (e não 0): volume 0 falso faria o Alto Grau NÃO acionar e uma
            # base gigante seria extraída inteira. Quem chama decide abortar.
            log.warning("⚠️  Erro ao consultar volume: %s", e)
            return None

    async def selecionar_alto_grau(self, canal: str) -> int:
        """
        Aplica o filtro Grau Fidelidade Cli Rede de forma iterativa e dinâmica.

        Hierarquia: Hera → Poseidon → Hades → Atena → Apollo
        A cada nível adicionado, verifica o volume na tabela Base de Números.
        Para quando o volume entra na faixa do canal ou quando ultrapassaria o máximo.

        Limites por canal:
          PUSH:        alvo ~80k, máx 90k
          SMS:         máx 20k
          WTP API:     máx 2k
          WTP EMERCADO: máx 20k
        """
        vol_min, vol_max = VOLUME_ALVO.get(canal.upper(), (0, 999_999))
        log.info("    🏆 Alto Grau dinâmico | canal: %s | alvo: %d–%d", canal, vol_min, vol_max)

        niveis_aplicados  = []
        volume_anterior   = 0
        niveis_anteriores = []

        # Obtém handle do campo uma única vez (fora do loop)
        field_r = await self._call(
            self._app_handle, "GetField",
            {"qFieldName": "Grau Fidelidade Cli Rede"}
        )
        fh = field_r.get("qReturn", {}).get("qHandle")
        if not fh:
            log.warning("    ⚠️  Campo 'Grau Fidelidade Cli Rede' não encontrado — Alto Grau abortado")
            return 0

        for nivel in HIERARQUIA_ALTO_GRAU:
            niveis_aplicados.append(nivel)

            # Usa qNums hardcoded — garante seleção mesmo quando graus estão
            # "excluídos" no estado filtrado atual e não aparecem no HyperCube.
            q_field_values = [
                {"qText": n, "qIsNumeric": True, "qNumber": GRAU_QNUM[n]}
                for n in niveis_aplicados
            ]
            sel_r = await self._call(fh, "SelectValues", {
                "qFieldValues": q_field_values,
                "qToggleMode":  False,
                "qSoftLock":    False,
            })
            if not (sel_r.get("qReturn", False) or sel_r.get("qSuccess", False)):
                log.warning("    ⚠️  SelectValues falhou para graus: %s", niveis_aplicados)

            volume = await self.obter_volume_atual()
            if volume is None:
                # Leitura falhou — não dá para decidir com segurança; mantém a
                # seleção anterior (mais restritiva) em vez de arriscar estourar.
                log.warning("    ⚠️  Leitura de volume falhou — mantendo nível anterior.")
                if niveis_anteriores:
                    q_ant = [{"qText": n, "qIsNumeric": True, "qNumber": GRAU_QNUM[n]}
                             for n in niveis_anteriores]
                    await self._call(fh, "SelectValues", {
                        "qFieldValues": q_ant, "qToggleMode": False, "qSoftLock": False})
                return volume_anterior
            log.info("    📊 %s → %d números", " + ".join(niveis_aplicados), volume)

            if volume > vol_max:
                # Ultrapassou o limite — recuar para configuração anterior
                if niveis_anteriores:
                    q_anteriores = [
                        {"qText": n, "qIsNumeric": True, "qNumber": GRAU_QNUM[n]}
                        for n in niveis_anteriores
                    ]
                    await self._call(fh, "SelectValues", {
                        "qFieldValues": q_anteriores,
                        "qToggleMode":  False,
                        "qSoftLock":    False,
                    })
                    log.info("    ↩️  Recuando para [%s] — volume %d excede máx %d",
                             " + ".join(niveis_anteriores), volume, vol_max)
                    return volume_anterior
                else:
                    log.warning("    ⚠️  Mesmo Hera (%d) excede o máx %d — usando Hera", volume, vol_max)
                    return volume

            volume_anterior   = volume
            niveis_anteriores = niveis_aplicados[:]

            # Early stop APENAS para canais com alvo mínimo real (ex: PUSH ≥ 70k)
            if vol_min > 0 and vol_min <= volume <= vol_max:
                log.info("    ✅ Volume %d dentro da faixa alvo [%d–%d]", volume, vol_min, vol_max)
                return volume

        log.info("    ℹ️  Hierarquia completa — volume final: %d", volume_anterior)
        return volume_anterior

    async def aplicar_bookmark(self, bookmark_id: str) -> bool:
        """
        Aplica um bookmark (marcador) publicado pelo seu qId.
        Deve ser chamado ANTES dos demais filtros (Data Mov, Rede, etc.)
        para que as seleções seguintes se sobreponham ao estado do bookmark.
        """
        result = await self._call(self._app_handle, "ApplyBookmark", {"qId": bookmark_id})
        # Engine API pode retornar qReturn ou qSuccess dependendo da versão
        ok = result.get("qReturn", False) or result.get("qSuccess", False)
        if ok:
            log.info("    🔖 Bookmark aplicado: %s", bookmark_id)
        else:
            log.warning("    ⚠️  ApplyBookmark falhou para ID: %s | resposta: %s", bookmark_id, result)
        return ok

    async def selecionar_wildcard(self, campo: str, pattern: str) -> bool:
        """
        Seleciona valores via busca com wildcard (ex: '*GRANBON*').
        Usa SearchObjects + AcceptListObjectSearchedValues via objeto de sessão,
        ou fallback via Select com qMatch wildcard direto no campo.
        """
        log.info("    🔍 Wildcard '%s' em '%s'", pattern, campo)
        try:
            result = await self._call(
                self._app_handle,
                "GetField",
                {"qFieldName": campo}
            )
            field_handle = result.get("qReturn", {}).get("qHandle")
            if not field_handle:
                log.warning("    ⚠️  Campo '%s' não encontrado para wildcard", campo)
                return False

            await self._call(
                field_handle,
                "Select",
                {"qMatch": pattern, "qSoftLock": False}
            )
            log.info("    ✅ Wildcard '%s' aplicado em '%s'", pattern, campo)
            return True
        except Exception as e:
            log.warning("    ⚠️  Erro wildcard '%s' em '%s': %s", pattern, campo, e)
            return False

    async def _valores_que_casam_wildcard(self, campo: str, pattern: str) -> list[str]:
        """
        Descobre valores de um campo que casam com um wildcard, SEM alterar
        seleções no app. Usa listbox de sessão + SearchListObjectFor + GetLayout.
        Retorna lista de qText.
        """
        listbox_def = {
            "qInfo": {"qType": f"WildSearch_{campo[:20]}"},
            "qListObjectDef": {
                "qDef": {"qFieldDefs": [campo]},
                "qInitialDataFetch": [{
                    "qTop": 0, "qLeft": 0, "qWidth": 1, "qHeight": 10000,
                }],
            },
        }
        try:
            r = await self._call(self._app_handle, "CreateSessionObject", listbox_def)
            h = r.get("qReturn", {}).get("qHandle")
            if not h:
                return []
            await self._call(h, "SearchListObjectFor", {
                "qPath": "/qListObjectDef",
                "qMatch": pattern,
            })
            layout = await self._call(h, "GetLayout", {})
            valores: list[str] = []
            matrix = (layout.get("qLayout", {})
                            .get("qListObject", {})
                            .get("qDataPages", [{}])[0]
                            .get("qMatrix", []))
            for row in matrix:
                if row and row[0].get("qText"):
                    valores.append(row[0]["qText"])
            try:
                await self._call(h, "Destroy", {})
            except Exception:
                pass
            return valores
        except Exception as e:
            log.warning("    ⚠️  Erro busca wildcard '%s' em '%s': %s", pattern, campo, e)
            return []

    async def selecionar_wildcards_or(self, campo: str, patterns: list[str]) -> bool:
        """
        Aplica múltiplos wildcards no mesmo campo com lógica OR.
        Estratégia:
          1. Primeiro pattern → Field.Select(qMatch) tradicional.
          2. Patterns subsequentes → descobre valores via listbox de sessão +
             SearchListObjectFor, depois SelectValues com qToggleMode=True
             para adicionar à seleção atual (sem substituir).
        """
        if not patterns:
            return False
        if len(patterns) == 1:
            return await self.selecionar_wildcard(campo, patterns[0])

        log.info("    🔍 Wildcards OR em '%s': %s", campo, patterns)

        # 1) Primeiro: Select tradicional
        sucesso = await self.selecionar_wildcard(campo, patterns[0])
        if not sucesso:
            return False

        # 2) Subsequentes: toggle aditivo
        r = await self._call(self._app_handle, "GetField", {"qFieldName": campo})
        field_handle = r.get("qReturn", {}).get("qHandle")
        if not field_handle:
            return False

        for pattern in patterns[1:]:
            valores = await self._valores_que_casam_wildcard(campo, pattern)
            if not valores:
                log.warning("    ⚠️  Pattern '%s' não retornou valores em '%s'", pattern, campo)
                continue
            q_field_values = [{"qText": v, "qIsNumeric": False} for v in valores]
            try:
                await self._call(field_handle, "SelectValues", {
                    "qFieldValues": q_field_values,
                    "qToggleMode":  True,
                    "qSoftLock":    False,
                })
                log.info("        ➕ '%s' adicionou %d valor(es) em '%s'",
                         pattern, len(valores), campo)
            except Exception as e:
                log.warning("    ⚠️  SelectValues toggle falhou para '%s': %s", pattern, e)

        return True

    async def _debug_campo_valores(self, campo: str, n_linhas: int = 60) -> list:
        """
        Diagnóstico: lê até n_linhas valores reais de um campo via HyperCube de sessão.
        Retorna lista de dicts {qText, qNum, qState} ou [] se falhar.
        Usado internamente para inspecionar campos problemáticos.
        """
        hc_def = {
            "qProp": {
                "qInfo": {"qType": f"DebugCube_{campo[:20]}"},
                "qHyperCubeDef": {
                    "qDimensions": [{
                        "qDef": {"qFieldDefs": [campo]},
                        "qNullSuppression": False,
                    }],
                    "qMeasures": [],
                    "qInitialDataFetch": [{
                        "qLeft": 0, "qTop": 0,
                        "qWidth": 2, "qHeight": n_linhas,
                    }],
                },
            }
        }
        try:
            r = await self._call(self._app_handle, "CreateSessionObject", hc_def)
            h = r.get("qReturn", {}).get("qHandle")
            if not h:
                return []
            layout = await self._call(h, "GetLayout", {})
            try:
                await self._call(h, "Destroy", {})
            except Exception:
                pass
            pages = (layout.get("qLayout", {})
                     .get("qHyperCube", {})
                     .get("qDataPages", []))
            valores = []
            for page in pages:
                for row in page.get("qMatrix", []):
                    if row:
                        cell = row[0]
                        valores.append({
                            "qText":  cell.get("qText", ""),
                            "qNum":   cell.get("qNum"),
                            "qState": cell.get("qState", ""),
                        })
            return valores
        except Exception as e:
            log.debug("    _debug_campo_valores falhou para '%s': %s", campo, e)
            return []

    async def selecionar_meses_sequencial(self, meses: list) -> bool:
        """
        Seleciona múltiplos meses no campo 'Mes Ano Mov'.

        Estratégia multi-camada:
          A) Lê valores reais do campo via HyperCube de sessão (GetLayout retorna
             qDataPages com qText + qNum de cada valor)
          B) Usa esses qNum para chamar SelectValues(qIsNumeric=True)
          C) Fallback: Select(qMatch) individual por mês se (B) falhar
          D) Diagnóstico pós-seleção via GetCurrentSelections
        """
        if not meses:
            return False

        log.info("    📅 Selecionando %d meses em 'Mes Ano Mov': %s", len(meses), meses)

        # ── A: ler valores reais do campo via HyperCube ──────────────────────
        valores_campo = await self._debug_campo_valores("Mes Ano Mov", n_linhas=60)

        if valores_campo:
            log.info("    📋 %d valores lidos de 'Mes Ano Mov' via HyperCube:"
                     " primeiros 5 → %s",
                     len(valores_campo),
                     [(v["qText"], v["qNum"]) for v in valores_campo[:5]])

            # Construir mapa text_lower → qNum
            valor_map: dict[str, float] = {
                v["qText"].lower().strip(): v["qNum"]
                for v in valores_campo
                if v["qNum"] is not None
            }

            # ── B: SelectValues com qIsNumeric=True ─────────────────────────
            q_field_values = []
            for mes in meses:
                key = mes.lower().strip()
                if key in valor_map:
                    q_field_values.append({
                        "qText": mes,
                        "qNum":  valor_map[key],
                        "qIsNumeric": True,
                    })
                    log.info("    🗓️  '%s' → qNum=%.0f", mes, valor_map[key])
                else:
                    log.warning("    ⚠️  '%s' não encontrado. Valores disponíveis: %s",
                                mes, [v["qText"] for v in valores_campo])

            if q_field_values:
                field_r = await self._call(
                    self._app_handle, "GetField", {"qFieldName": "Mes Ano Mov"}
                )
                fh = field_r.get("qReturn", {}).get("qHandle")
                if fh:
                    sel = await self._call(fh, "SelectValues", {
                        "qFieldValues": q_field_values,
                        "qToggleMode": False,
                        "qSoftLock": False,
                    })
                    if sel.get("qReturn", False):
                        log.info("    ✅ %d meses selecionados via SelectValues(qNum)",
                                 len(q_field_values))
                        await self._verificar_selecao_atual("Mes Ano Mov")
                        return True
                    log.warning("    ⚠️  SelectValues(qNum) retornou False")
        else:
            log.warning("    ⚠️  HyperCube não retornou valores — campo pode ser"
                        " expressão calculada ou não associado ao data model")

        # ── C: fallback — Select(qMatch) individual por mês ─────────────────
        log.info("    🔄 Fallback: Select(qMatch) individual por mês")
        field_r = await self._call(
            self._app_handle, "GetField", {"qFieldName": "Mes Ano Mov"}
        )
        fh = field_r.get("qReturn", {}).get("qHandle")
        if not fh:
            log.warning("    ⚠️  GetField 'Mes Ano Mov' falhou")
            return False

        for mes in meses:
            pattern = f"*{mes}*"
            log.info("    🔍 Select(qMatch='%s') em 'Mes Ano Mov'", pattern)
            await self._call(fh, "Select", {"qMatch": pattern, "qSoftLock": False})
            await asyncio.sleep(0.2)

        await self._verificar_selecao_atual("Mes Ano Mov")
        return True

    async def _verificar_selecao_atual(self, campo: str) -> None:
        """
        Diagnóstico: consulta GetCurrentSelections e loga se 'campo' aparece
        como selecionado no estado atual do app.
        """
        try:
            r = await self._call(
                self._app_handle, "GetCurrentSelections",
                {"qStateName": "$"}
            )
            sels = r.get("qReturn", []) if isinstance(r, dict) else r
            if not isinstance(sels, list):
                sels = r.get("qSelections", [])
            encontrado = [s for s in sels if s.get("qField") == campo]
            if encontrado:
                log.info("    🔎 GetCurrentSelections: '%s' = %s",
                         campo, encontrado[0].get("qSelected", "?"))
            else:
                campos_sel = [s.get("qField") for s in sels]
                log.warning("    🔎 GetCurrentSelections: '%s' NÃO aparece nas seleções."
                            " Campos selecionados: %s", campo, campos_sel)
        except Exception as e:
            log.warning("    _verificar_selecao_atual falhou: %s", e)

    async def selecionar_via_listbox(self, obj_id: str, valores_alvo: list) -> bool:
        """
        Seleciona valores num objeto listbox existente da sheet usando
        SelectListObjectValues com qElemNumbers — exatamente como o Qlik UI
        faz internamente quando o usuário clica num valor de filtro.

        Por que isso é diferente de GetField + SelectValues:
        - GetField opera no campo isolado do data model (estado pode não propagar)
        - O listbox object tem contexto completo da sheet e seu estado associativo
        - SelectListObjectValues é o método nativo que o frontend chama

        Parâmetros:
            obj_id       : ID do objeto listbox (filho do filterpane)
            valores_alvo : lista de strings (qText) a selecionar, case-insensitive
        """
        log.info("    🎯 Selecionando via listbox '%s': %s", obj_id, valores_alvo)
        alvo_lower = {v.lower().strip() for v in valores_alvo}

        try:
            # ── 0. Inicializar contexto da sheet ─────────────────────────────
            # O Qlik Engine é lazy: objetos de uma sheet só ficam com dados
            # DEPOIS que a sheet é "subscrita" (GetObject no sheet + GetLayout).
            # Sem isso, GetListObjectData retorna sempre [].
            sheet_r = await self._call(
                self._app_handle, "GetObject", {"qId": QLIK_SHEET_DISPARO}
            )
            sheet_h = sheet_r.get("qReturn", {}).get("qHandle")
            if sheet_h:
                await self._call(sheet_h, "GetLayout", {})
                log.debug("    Sheet '%s' inicializada (handle %d)",
                          QLIK_SHEET_DISPARO, sheet_h)
            await asyncio.sleep(0.3)   # aguarda propagação no engine

            # ── 1. Obter handle do objeto existente ──────────────────────────
            obj_r = await self._call(self._app_handle, "GetObject", {"qId": obj_id})
            obj_h = obj_r.get("qReturn", {}).get("qHandle")
            if not obj_h:
                log.warning("    ⚠️  Handle não obtido para listbox '%s'", obj_id)
                return False

            # Chamar GetLayout antes de GetListObjectData para forçar inicialização
            init_r  = await self._call(obj_h, "GetLayout", {})
            init_lay = init_r.get("qLayout", {})
            log.debug("    GetLayout keys para '%s': %s",
                      obj_id, list(init_lay.keys()))

            # ── 2. Buscar dados com element numbers ──────────────────────────
            # Tenta dois caminhos possíveis conforme a versão do Qlik Engine.
            pages = []
            for q_path in ("/qListObjectDef", "/qUndoExclude/qListObjectDef"):
                data_r = await self._call(obj_h, "GetListObjectData", {
                    "qPath":  q_path,
                    "qPages": [{"qLeft": 0, "qTop": 0, "qWidth": 1, "qHeight": 200}],
                })
                pages = data_r.get("qReturn", [])
                if pages:
                    log.debug("    GetListObjectData funcionou com qPath='%s'", q_path)
                    break

            # Fallback: GetLayout (para objetos com qInitialDataFetch configurado)
            if not pages:
                log.debug("    GetListObjectData vazio — lendo qDataPages do GetLayout")
                pages = init_lay.get("qListObject", {}).get("qDataPages", [])
                if pages:
                    log.debug("    qDataPages encontradas no GetLayout: %d página(s)",
                              len(pages))

            if not pages:
                # Log detalhado para diagnóstico
                list_obj = init_lay.get("qListObject", {})
                dim_info = list_obj.get("qDimensionInfo", {})
                log.warning(
                    "    ⚠️  Nenhuma página de dados para listbox '%s'. "
                    "Layout keys: %s | qListObject keys: %s | qDimensionInfo: %s",
                    obj_id,
                    list(init_lay.keys()),
                    list(list_obj.keys()),
                    dim_info.get("qFallbackTitle", "?"),
                )
                return False

            # ── 3. Mapear qText → qElemNumber ────────────────────────────────
            elem_map: dict[str, int] = {}
            for page in pages:
                for row in page.get("qMatrix", []):
                    if row:
                        cell   = row[0]
                        q_text = cell.get("qText", "").lower().strip()
                        q_elem = cell.get("qElemNumber")
                        if q_text and q_elem is not None:
                            elem_map[q_text] = q_elem

            log.info("    📋 Listbox '%s': %d valores lidos. Amostra: %s",
                     obj_id, len(elem_map),
                     list(elem_map.items())[:5])

            # ── 4. Resolver element numbers dos valores alvo ─────────────────
            elems = []
            for alvo in alvo_lower:
                if alvo in elem_map:
                    elems.append(elem_map[alvo])
                    log.info("    🗓️  '%s' → qElemNumber=%d", alvo, elem_map[alvo])
                else:
                    log.warning("    ⚠️  '%s' não encontrado no listbox"
                                " (disponíveis: %s)", alvo, list(elem_map.keys()))

            if not elems:
                log.warning("    ⚠️  Nenhum element number resolvido")
                return False

            # ── 5. SelectListObjectValues com element numbers ─────────────────
            sel_r = await self._call(obj_h, "SelectListObjectValues", {
                "qPath":       "/qListObjectDef",
                "qValues":     elems,
                "qToggleMode": False,
                "qSoftLock":   False,
            })
            ok = sel_r.get("qReturn", False)
            if ok:
                log.info("    ✅ %d valores selecionados via SelectListObjectValues"
                         " (listbox '%s')", len(elems), obj_id)
            else:
                log.warning("    ⚠️  SelectListObjectValues retornou False"
                            " para listbox '%s'", obj_id)
            return ok

        except RuntimeError as e:
            if "Method not found" in str(e):
                log.warning("    ⚠️  SelectListObjectValues não existe nesta versão"
                            " do Qlik Engine ('%s')", obj_id)
            else:
                log.warning("    ⚠️  Erro em selecionar_via_listbox: %s", e)
            return False
        except Exception as e:
            log.warning("    ⚠️  Erro em selecionar_via_listbox: %s", e)
            return False

    async def selecionar_via_filterpane(
        self,
        fp_id: str,
        child_id: str,
        valores_alvo: list,
    ) -> bool:
        """
        Seleciona valores em um filho do filterpane operando no OBJETO PAI.

        Por que isso funciona onde selecionar_via_listbox falha:
        - Filhos de filterpane são "static children" — suas definições vivem
          em qChildListDef do pai, não em seus próprios property trees.
        - GetListObjectData no FILHO falha: "Sub object path not found" porque
          o filho não tem /qListObjectDef próprio.
        - A solução é chamar GetListObjectData no PAI com o path correto que
          navega até a definição do filho.

        Parâmetros:
            fp_id        : qId do filterpane pai (ex: 'PDYXB')
            child_id     : qId do filho listbox a selecionar
            valores_alvo : lista de strings (qText), case-insensitive
        """
        log.info("    🎯 Selecionando via filterpane pai '%s', filho '%s': %s",
                 fp_id, child_id, valores_alvo)
        alvo_lower = {v.lower().strip() for v in valores_alvo}

        try:
            # ── 0. Inicializar contexto da sheet (mesmo que selecionar_via_listbox)
            sheet_r = await self._call(
                self._app_handle, "GetObject", {"qId": QLIK_SHEET_DISPARO}
            )
            sheet_h = sheet_r.get("qReturn", {}).get("qHandle")
            if sheet_h:
                await self._call(sheet_h, "GetLayout", {})
            await asyncio.sleep(0.3)

            # ── 1. Handle do filterpane pai ───────────────────────────────────
            fp_r = await self._call(self._app_handle, "GetObject", {"qId": fp_id})
            fp_h = fp_r.get("qReturn", {}).get("qHandle")
            if not fp_h:
                log.warning("    ⚠️  Handle não obtido para filterpane '%s'", fp_id)
                return False
            log.info("    🗂️  Filterpane '%s' handle: %d", fp_id, fp_h)

            # ── 1b. Tentar GetProperties para descobrir estrutura real ─────────
            props_keys: list = []
            children_in_props: list = []
            for method in ("GetProperties", "GetNxProperties"):
                try:
                    props_r = await self._call(fp_h, method, {})
                    qprop = props_r.get("qProp", props_r)
                    props_keys = list(qprop.keys()) if isinstance(qprop, dict) else []
                    log.info("    🔍 %s keys: %s", method, props_keys)
                    # Procurar onde estão os filhos na árvore de propriedades
                    for k in ("qUndoExclude", "children", "items", "qChildListDef"):
                        if k in qprop:
                            val = qprop[k]
                            log.info("    🔍 props['%s'] type=%s", k, type(val).__name__)
                            if isinstance(val, dict):
                                log.info("    🔍 props['%s'] keys=%s", k, list(val.keys()))
                                # Procurar listas dentro
                                for kk, vv in val.items():
                                    if isinstance(vv, list) and vv:
                                        log.info("    🔍 props['%s']['%s'][0] keys=%s",
                                                 k, kk, list(vv[0].keys()) if isinstance(vv[0], dict) else "?")
                            elif isinstance(val, list) and val:
                                first = val[0]
                                if isinstance(first, dict):
                                    log.info("    🔍 props['%s'][0] keys=%s", k, list(first.keys()))
                                    children_in_props = val
                    break
                except Exception as pe:
                    log.info("    🔍 %s não disponível: %s", method, pe)

            # ── 2. Layout do pai → descobrir índice do filho ──────────────────
            layout_r = await self._call(fp_h, "GetLayout", {})
            fp_layout = layout_r.get("qLayout", {})
            children  = fp_layout.get("qChildList", {}).get("qItems", [])
            log.info("    🗂️  Filterpane layout keys: %s | %d filhos em qChildList",
                     list(fp_layout.keys()), len(children))

            child_idx = None
            for i, item in enumerate(children):
                item_id = item.get("qInfo", {}).get("qId", "")
                item_keys = list(item.keys())
                if i < 3:  # mostra estrutura dos primeiros filhos
                    log.info("    🗂️  child[%d] id='%s' keys=%s", i, item_id, item_keys)
                if item_id == child_id:
                    child_idx = i
                    field = (item.get("qListObject", {})
                                 .get("qDimensionInfo", {})
                                 .get("qGroupFallbackTitles", ["?"])[0])
                    log.info("    🗂️  Filho '%s' → índice %d (campo: '%s')",
                             child_id, i, field)
                    break

            if child_idx is None:
                found_ids = [c.get("qInfo", {}).get("qId") for c in children]
                log.warning("    ⚠️  Filho '%s' não encontrado no filterpane."
                            " IDs: %s", child_id, found_ids)
                return False

            # Índice alternativo: posição nos filhos de GetProperties (se disponível)
            prop_idx = child_idx  # fallback: mesma posição
            if children_in_props:
                for j, pc in enumerate(children_in_props):
                    pc_id = (pc.get("qInfo", {}).get("qId", "")
                             if isinstance(pc, dict) else "")
                    if pc_id == child_id:
                        prop_idx = j
                        log.info("    🗂️  Índice nos props: %d", j)
                        break

            # ── 3. Tentar múltiplos formatos de path — AGORA COM LOGS VISÍVEIS ─
            candidate_paths = [
                f"/qUndoExclude/qChildListDef/items/{child_idx}/data/qListObjectDef",
                f"/qUndoExclude/qChildListDef/items/{child_idx}/qListObjectDef",
                f"/qUndoExclude/items/{child_idx}/qListObjectDef",
                f"/qUndoExclude/items/{prop_idx}/qListObjectDef",
                f"/qChildListDef/items/{child_idx}/qListObjectDef",
                f"/qChildListDef/{child_idx}/qListObjectDef",
                f"/qUndoExclude/qChildListDef/{child_idx}/qListObjectDef",
                f"/qUndoExclude/children/{child_idx}/qListObjectDef",
            ]

            pages    = []
            ok_path  = None
            for path in candidate_paths:
                try:
                    data_r = await self._call(fp_h, "GetListObjectData", {
                        "qPath":  path,
                        "qPages": [{"qLeft": 0, "qTop": 0,
                                    "qWidth": 1, "qHeight": 200}],
                    })
                    pages = data_r.get("qReturn", [])
                    if pages:
                        ok_path = path
                        log.info("    ✅ GetListObjectData funcionou: path='%s'", path)
                        break
                    log.warning("    🔸 Path '%s' → vazio (sem dados)", path)
                except RuntimeError as pe:
                    log.warning("    🔸 Path '%s' → erro: %s", path, pe)

            if not pages:
                log.warning("    ⚠️  Todos os %d paths falharam para filho '%s'",
                            len(candidate_paths), child_id)
                return False

            # ── 4. Mapear qText → qElemNumber ────────────────────────────────
            elem_map: dict[str, int] = {}
            for page in pages:
                for row in page.get("qMatrix", []):
                    if row:
                        cell   = row[0]
                        q_text = cell.get("qText", "").lower().strip()
                        q_elem = cell.get("qElemNumber")
                        if q_text and q_elem is not None:
                            elem_map[q_text] = q_elem

            log.info("    📋 %d valores lidos via filterpane. Amostra: %s",
                     len(elem_map), list(elem_map.items())[:5])

            # ── 5. Resolver element numbers ───────────────────────────────────
            elems = []
            for alvo in alvo_lower:
                if alvo in elem_map:
                    elems.append(elem_map[alvo])
                    log.info("    🗓️  '%s' → qElemNumber=%d", alvo, elem_map[alvo])
                else:
                    log.warning("    ⚠️  '%s' não encontrado (disponíveis: %s)",
                                alvo, list(elem_map.keys()))

            if not elems:
                log.warning("    ⚠️  Nenhum element number resolvido")
                return False

            # ── 6. SelectListObjectValues no PAI com path do filho ────────────
            sel_r = await self._call(fp_h, "SelectListObjectValues", {
                "qPath":       ok_path,
                "qValues":     elems,
                "qToggleMode": False,
                "qSoftLock":   False,
            })
            ok = sel_r.get("qReturn", False)
            if ok:
                log.info("    ✅ %d valores selecionados via filterpane"
                         " (filho '%s', path='%s')", len(elems), child_id, ok_path)
            else:
                log.warning("    ⚠️  SelectListObjectValues retornou False"
                            " (filho '%s')", child_id)
            return ok

        except RuntimeError as e:
            if "Method not found" in str(e):
                log.warning("    ⚠️  Método não disponível nesta versão Qlik"
                            " (filterpane '%s'): %s", fp_id, e)
            else:
                log.warning("    ⚠️  Erro em selecionar_via_filterpane: %s", e)
            return False
        except Exception as e:
            log.warning("    ⚠️  Erro em selecionar_via_filterpane: %s", e)
            return False

    async def selecionar_via_listbox_ano_mes(
        self,
        listbox_ano_id: str,
        listbox_mes_id: str,
        meses: list,
    ) -> bool:
        """
        Segunda tentativa de filtro de data: seleciona via listboxes separados
        'Ano' e 'Mês' (campos Ano Mov + Mes Mov) usando SelectListObjectValues.

        Atenção: pode over-selecionar quando os meses cruzam anos (ex: dez 2025
        + jan 2026) porque Ano e Mês são campos independentes. Use apenas como
        fallback quando o listbox 'Mês Ano' não funcionar.

        Parâmetros:
            listbox_ano_id  : ID do objeto listbox para 'Ano Mov'
            listbox_mes_id  : ID do objeto listbox para 'Mes Mov'
            meses           : lista 'mmm yyyy' (ex: ['jan 2026', 'fev 2026'])
        """
        log.info("    🎯 Fallback: selecionando Ano + Mês via listboxes separados")

        # Extrair anos e meses únicos da lista
        anos_str  = sorted(set(m.split()[-1] for m in meses))
        meses_str = sorted(set(m.split()[0]  for m in meses))
        log.info("    📅 Anos: %s | Meses: %s", anos_str, meses_str)

        ok_ano = await self.selecionar_via_listbox(listbox_ano_id, anos_str)
        if not ok_ano:
            log.warning("    ⚠️  Seleção de Ano via listbox falhou")

        ok_mes = await self.selecionar_via_listbox(listbox_mes_id, meses_str)
        if not ok_mes:
            log.warning("    ⚠️  Seleção de Mês via listbox falhou")

        return ok_ano and ok_mes

    async def selecionar_por_data_mov(self, n_dias: int) -> bool:
        """
        Seleciona os últimos N dias via campo 'Data Mov' — campo base em VENDA_CABEC.

        Por que Data Mov e não Mes Mov:
        ─────────────────────────────────────────────────────────────────────
        Diagnóstico --test-date-filter (2026-04-14) revelou:
          • Ano Mov  → propaga para BASE (1.4M → 541K) ✅
          • Mes Mov  → NÃO propaga (permanece em 1.4M)  ❌

        Lógica de período (sem regra de quinzena):
          data_inicio = hoje - n_dias
          data_fim    = hoje
          3 MESES → 90 dias | 6 MESES → 180 dias | 90 DIAS → 90 dias

        Estratégia:
          1. Lê todos os valores de Data Mov via HyperCube de sessão
          2. Converte serial Qlik → date Python
          3. Filtra datas dentro da janela [hoje - n_dias, hoje]
          4. Seleciona via GetField + SelectValues
        """
        from datetime import timedelta
        hoje        = date.today()
        data_inicio = hoje - timedelta(days=n_dias)

        log.info("    📅 Selecionando via Data Mov — últimos %d dias (%s → %s)",
                 n_dias, data_inicio.strftime("%d/%m/%Y"), hoje.strftime("%d/%m/%Y"))

        # ── 1. Ler todos os valores de Data Mov via HyperCube ─────────────────
        datas = await self._debug_campo_valores("Data Mov", n_linhas=1300)
        if not datas:
            log.warning("    ⚠️  Data Mov não retornou valores via HyperCube")
            return False
        log.info("    📋 Data Mov: %d valores lidos. Amostra qText: %s",
                 len(datas), [d["qText"] for d in datas[:3]])

        # ── 2. Filtrar datas dentro da janela ─────────────────────────────────
        q_field_values: list = []
        datas_encontradas: list = []
        for d in datas:
            q_num = d.get("qNum")
            if q_num is None:
                continue
            try:
                if q_num != q_num:   # float NaN check
                    continue
            except Exception:
                continue
            dt = _qlik_serial_to_date(q_num)
            if dt and data_inicio <= dt <= hoje:
                q_field_values.append({
                    "qText":      d["qText"],
                    "qIsNumeric": True,
                    "qNumber":    q_num,
                })
                datas_encontradas.append(d["qText"])

        log.info("    📋 %d/%d datas na faixa alvo. Amostra: %s",
                 len(q_field_values), len(datas), datas_encontradas[:5])

        if not q_field_values:
            log.warning("    ⚠️  Nenhuma data encontrada nos últimos %d dias. "
                        "Verifique se o período existe no app Qlik.", n_dias)
            return False

        # ── 3. GetField + SelectValues ────────────────────────────────────────
        field_r = await self._call(
            self._app_handle, "GetField", {"qFieldName": "Data Mov"}
        )
        fh = field_r.get("qReturn", {}).get("qHandle")
        if not fh:
            log.warning("    ⚠️  GetField 'Data Mov' não retornou handle")
            return False

        sel_r = await self._call(fh, "SelectValues", {
            "qFieldValues": q_field_values,
            "qToggleMode":  False,
            "qSoftLock":    False,
        })
        ok = sel_r.get("qReturn", False)
        if ok:
            log.info("    ✅ %d datas selecionadas em 'Data Mov' (últimos %d dias)",
                     len(q_field_values), n_dias)
        else:
            log.warning("    ⚠️  SelectValues em 'Data Mov' retornou False")
        return ok

    async def selecionar_por_ano_mes(self, meses: list) -> bool:
        """
        Seleciona período via campos 'Ano' + 'Mês' (Master Calendar) em vez
        de 'Mes Ano Mov'.

        Raciocínio: 'Mes Ano Mov' aceita SelectValues(qNum) mas não filtra a
        base de números — possivelmente por ser campo calculado/derivado sem
        associação direta. 'Ano' e 'Mês' são campos do Master Calendar com
        ligação direta à tabela de fatos.

        Atenção — cross-year: se os meses cruzarem anos (ex: nov 2025 + jan 2026),
        a seleção Ano=[2025,2026] + Mês=[nov,jan] incluirá Nov 2026 e Jan 2025
        também. Para o caso atual (todos em 2026) não há problema.

        Parâmetro:
            meses: lista no formato "mmm yyyy" (ex: ["abr 2026", "jan 2026"])
        """
        if not meses:
            return False

        # ── Extrair anos e abreviações de mês ──────────────────────────────
        try:
            anos      = sorted(set(int(m.split()[-1]) for m in meses))
            meses_abrev = [m.split()[0] for m in meses]  # ["abr", "mar", ...]
        except Exception as e:
            log.warning("    ⚠️  Erro ao parsear meses '%s': %s", meses, e)
            return False

        cross_year = (len(anos) > 1)
        if cross_year:
            log.warning("    ⚠️  Cross-year detectado %s — meses de outros anos "
                        "no mesmo período podem ser incluídos", anos)

        log.info("    📅 Selecionando via Ano+Mês: anos=%s meses=%s", anos, meses_abrev)

        # ── Probar campo de Ano — ordem de prioridade descoberta no dump ──────
        # Dump revelou: "Ano Mov" e "Mes Mov" existem como dims em HyperCubes.
        # "Ano" e "Mês" não existem como campos independentes (GetField ❌).
        campo_ano_candidatos = ["Ano Mov", "Ano", "ANO", "AnoMov"]
        campo_ano_ok   = None
        vals_ano       = []
        for candidato in campo_ano_candidatos:
            vals = await self._debug_campo_valores(candidato, n_linhas=10)
            if vals:
                log.info("    📋 Ano — campo '%s' encontrado. Amostra: %s",
                         candidato, [(v["qText"], v["qNum"]) for v in vals[:3]])
                campo_ano_ok = candidato
                vals_ano     = vals
                break

        if not campo_ano_ok:
            log.warning("    ⚠️  Nenhum campo de Ano encontrado (tentei: %s)",
                        campo_ano_candidatos)
        else:
            # Detectar formato: numérico texto ("2026") ou número
            amostra_texto = vals_ano[0]["qText"] if vals_ano else ""
            valores_ano = [str(a) for a in anos]   # ex: ["2026"]
            ok_ano = await self.selecionar_valores(campo_ano_ok, valores_ano)
            log.info("    %s Ano '%s' selecionado em '%s'",
                     "✅" if ok_ano else "⚠️ ", valores_ano, campo_ano_ok)

        # ── Probar campo de Mês — ordem de prioridade ───────────────────────
        campo_mes_candidatos = ["Mes Mov", "Mês", "Mes", "MES", "MesMov"]
        campo_mes_ok = None
        vals_mes     = []
        for candidato in campo_mes_candidatos:
            vals = await self._debug_campo_valores(candidato, n_linhas=15)
            if vals:
                log.info("    📋 Mês — campo '%s' encontrado. Amostra: %s",
                         candidato, [v["qText"] for v in vals[:4]])
                campo_mes_ok = candidato
                vals_mes     = vals
                break

        if not campo_mes_ok:
            log.warning("    ⚠️  Nenhum campo de Mês encontrado (tentei: %s)",
                        campo_mes_candidatos)
            return bool(campo_ano_ok)

        # Adaptar capitalização: se campo mostra "Jan" → capitalize; "jan" → lower
        amostra_mes = vals_mes[0]["qText"] if vals_mes else ""
        if amostra_mes and amostra_mes[0].isupper():
            meses_para_sel = [m.capitalize() for m in meses_abrev]
        else:
            meses_para_sel = [m.lower() for m in meses_abrev]

        log.info("    📅 Meses a selecionar em '%s': %s", campo_mes_ok, meses_para_sel)
        ok_mes = await self.selecionar_valores(campo_mes_ok, meses_para_sel)
        log.info("    %s Mês '%s' selecionado em '%s'",
                 "✅" if ok_mes else "⚠️ ", meses_para_sel, campo_mes_ok)

        return bool(campo_ano_ok) or ok_mes

    async def desconectar(self):
        if self.ws:
            await self.ws.close()
            log.info("🔌 WebSocket encerrado")


# ═══════════════════════════════════════════════════════════════════════════════
#  PARTE 3 — INTERPRETAÇÃO DO CLUSTER (idêntica ao Plano C)
# ═══════════════════════════════════════════════════════════════════════════════

def _qlik_serial_to_date(serial: float):
    """
    Converte serial de data do Qlik (dias desde 30/12/1899) para date Python.
    Retorna None se o serial for inválido.
    """
    from datetime import date as _date, timedelta as _td
    try:
        return _date(1899, 12, 30) + _td(days=int(serial))
    except Exception:
        return None


MESES_PT = {
    1: "jan", 2: "fev", 3: "mar", 4: "abr",
    5: "mai", 6: "jun", 7: "jul", 8: "ago",
    9: "set", 10: "out", 11: "nov", 12: "dez",
}


def interpretar_cluster(cluster: str, rede_monday: str, canal: str) -> dict:
    """
    Converte o texto do Base Cluster em um dicionário de filtros Qlik.
    Retorna: {
        "Cliente Cadastrado": [...],
        "Mes Ano Mov": [...],
        "Rede Preferida": [...] ou "Loja Preferida": [...],
        "Grau Fidelidade Cli Rede": [...],   # se alto grau
        "Churn Cli Rede": [...],             # se churn
        "_bookmark_produto": "qId",          # se produto tem bookmark (aplicado primeiro)
        "Nome Secao": [...],                 # fallback: produto sem bookmark
        "Nome Departamento": [...],          # fallback: produto sem bookmark
        "Nome Categoria": [...],             # fallback: produto sem bookmark
        "Tipo Compra": [...],                # se atacado
        "dias_sem_compra": int ou None,      # para SelectAlternative via Qtd Dias Sem Venda Cli Rede
    }

    CAMPOS CONFIRMADOS NO MODELO (via --campos):
        "Cliente Cadastrado"       → tabela CLIENTE          ✅
        "Mes Ano Mov"              → tabela VENDA_CABEC       ✅ (era "Mês Ano" no UI)
        "Rede Preferida"           → tabela PARCEIRO_REDE_PREF ✅
        "Loja Preferida"           → tabela PARCEIRO_LOJA_PREF ✅
        "Grau Fidelidade Cli Rede" → tabela CEL_PARC_REDE     ✅
        "Churn Cli Rede"           → tabela CEL_MES_PARC_REDE  ✅
        "Nome Departamento"        → tabela PARCEIRO_PRODUTO   ✅
        "Nome Secao"               → tabela PARCEIRO_PRODUTO   ✅
        "Nome Categoria"           → tabela PARCEIRO_PRODUTO   ✅
        "Tipo Compra"              → tabela VENDA_CABEC        ✅
        "Qtd Dias Sem Venda Cli Rede" → tabela CEL_PARC_REDE  ✅ (era "Qtd Dias Sem Compra Cli Rede" no UI)
        Telefone: "Celular Sem Mascara Cli" → tabela CLIENTE   ✅
    """
    c = cluster.upper()
    filtros = {}

    # Regra 1 — Identificação
    # Ordem importa: NÃO CADASTRADOS primeiro (mais específico)
    if "NÃO CADASTRADOS" in c or "NAO CADASTRADOS" in c:
        filtros["Cliente Cadastrado"] = ["Não"]
    elif "CLIENTES IDENTIFICADOS" in c:
        filtros["Cliente Cadastrado"] = ["Sim", "Não"]
    else:
        filtros["Cliente Cadastrado"] = ["Sim"]  # CLIENTES CADASTRADOS (padrão)

    # Regra 2 — Período (Data Mov) + Inatividade (Qtd Dias Sem Venda Cli Rede)
    # Os dois PODEM coexistir (ex.: "3 MESES ... SEM COMPRA 15 DIAS"). Nesse caso o
    # período (dias_data_mov) é inserido — e portanto aplicado — ANTES da inatividade.
    # Conversão: N MESES → N × 30 dias | 90 DIAS → 90 dias.
    import re as _re
    match_meses           = _re.search(r"(\d+)\s*MESES?", c)
    match_dias_fixo       = _re.search(r"^(\d+)\s*DIAS?$", c.strip())  # "90 DIAS" isolado
    match_sem_compra_dias = _re.search(r"SEM COMPRAS?\s+(\d+)\s+DIAS?", c)
    match_sem_compra_mes  = _re.search(r"SEM COMPRAS?\s+EM\s+(\w+)", c)

    # 2a) Período em Data Mov — aplicado PRIMEIRO
    # Remove a frase de inatividade antes de procurar o período: em
    # "SEM COMPRAS 90 DIAS", o "90 DIAS" pertence à inatividade (2b) — sem isso,
    # os dois filtros contraditórios eram aplicados juntos e a base saía ~vazia.
    c_sem_inatividade = _re.sub(r"SEM COMPRAS?\s+\d+\s+DIAS?", " ", c)
    match_dias_periodo = _re.search(r"(\d+)\s*DIAS?\b", c_sem_inatividade)
    if match_meses:
        filtros["dias_data_mov"] = int(match_meses.group(1)) * 30
    elif match_dias_fixo:
        filtros["dias_data_mov"] = int(match_dias_fixo.group(1))
    elif match_dias_periodo:
        # "N DIAS" em qualquer posição (antes só o literal "90 DIAS" funcionava —
        # "COMPRADORES 60 DIAS" ficava silenciosamente sem período)
        filtros["dias_data_mov"] = int(match_dias_periodo.group(1))

    # 2b) Inatividade (Qtd Dias Sem Venda Cli Rede) — aplicado DEPOIS do período
    if match_sem_compra_dias:
        filtros["dias_sem_compra"] = int(match_sem_compra_dias.group(1))
    elif match_sem_compra_mes:
        filtros["Mes Ano Mov_alternativa"] = [match_sem_compra_mes.group(1)]

    # Regra 3 — Rede / Loja
    # Ordem de verificação: grupos de lojas → loja individual → rede do Monday.
    lojas_filtro: "list[str] | None" = None
    loja_keyword_log = ""

    # Grupos de lojas (múltiplas lojas por keyword — ex: LOJAS ATACK)
    for keyword, lojas in LOJA_GRUPO_MAP.items():
        if keyword.upper() in c:
            lojas_filtro = lojas
            loja_keyword_log = keyword
            break

    # Loja individual (se nenhum grupo foi detectado)
    if lojas_filtro is None:
        for keyword, qtext in LOJA_MAP.items():
            if keyword.upper() in c:
                lojas_filtro = [qtext]
                loja_keyword_log = keyword
                break

    if lojas_filtro:
        filtros["Loja Preferida"] = lojas_filtro
        log.debug("    🏪 Loja(s) detectada(s) no cluster: '%s' → %s",
                  loja_keyword_log, lojas_filtro)
    else:
        rede_qlik = REDE_MAP.get(rede_monday.upper(), "")
        if rede_qlik:
            filtros["Rede Preferida"] = [rede_qlik]

    # Regra 4 — Produtos
    # Detecção de negação: NÃO COMPRARAM X → seleciona X + SelectAlternativa
    negacao = "NÃO COMPRARAM" in c or "NAO COMPRARAM" in c

    # Tenta resolver por bookmark primeiro (mais específico antes do mais genérico)
    bookmark_id = None

    # Combinados — devem vir ANTES das detecções individuais
    _tem_acougue  = any(x in c for x in ["AÇOUGUE", "ACOUGUE", "CARNE"])
    _tem_bebidas  = any(x in c for x in ["BEBIDAS ALCOOLICAS", "BEBIDAS ALCOÓLICAS", "BEBIDA ALCOÓLICA"])
    _tem_flv      = "FLV" in c
    _tem_perf     = "PERFUMARIA" in c
    _tem_limpeza  = "LIMPEZA" in c

    _tem_padaria  = "PADARIA" in c
    _tem_vinhos    = "VINHOS" in c or "VINHO" in c
    _tem_queijos   = "QUEIJOS" in c or "QUEIJO" in c
    _tem_chocolate = any(x in c for x in ["CHOCOLATE","CHOCOLATES","PASCOA","PÁSCOA","BOMBONIER","BOMBONIERE"])
    _tem_saudabilidade = any(x in c for x in ["SAUDABILIDADE","SAUDÁVEL","SAUDAVEL","FITNESS","LACTEOS","LÁCTEOS","PROTEICOS"])
    _tem_mercearia = "MERCEARIA" in c
    _tem_peixaria  = "PEIXARIA" in c or "PEIXE" in c or "PEIXES" in c
    _tem_laticinios = any(x in c for x in ["LATICINIOS","LATICÍNIOS","LATICIONIOS","FRIOS"])
    _tem_lanchonete = any(x in c for x in ["LANCHONETE","LANCHONETES","FOOD STATION","FOOD STATIONS"])
    _tem_importados = "IMPORTADOS" in c or "IMPORTADO" in c
    _tem_adega = "ADEGA" in c
    _tem_album = any(x in c for x in ["ALBUM","ÁLBUM","ALBUNS","ÁLBUNS"])
    _tem_figurinha = "FIGURINHA" in c or "FIGURINHAS" in c
    # BEBIDAS em qualquer forma (alcoólica ou não) — o cluster sempre informa
    # explicitamente "BEBIDAS ALCOOLICAS" quando quer só as alcoólicas.
    _tem_bebidas_geral = "BEBIDAS" in c
    _tem_salgadinhos   = "SALGADINHOS" in c or "SALGADINHO" in c
    _tem_conveniencia  = "CONVENIÊNCIA" in c or "CONVENIENCIA" in c
    _tem_petiscos      = "PETISCOS" in c or "PETISCO" in c
    _tem_floricultura  = "FLORICULTURA" in c
    _tem_sorvete       = "SORVETE" in c or "SORVETES" in c

    # Regra 4 (bookmarks) — resolvida por bookmarks.json (data-driven, editável no app).
    # A ordem if/elif original virou regras com prioridade; ver carregar_bookmarks().
    bookmark_id = _resolver_bookmark(c)

    if bookmark_id:
        filtros["_bookmark_produto"] = bookmark_id
    else:
        # Fallback: filtro direto por campo (produtos sem bookmark)
        # — MERCEARIA, AÇOUGUE isolado, LIMPEZA isolada, PEIXARIA, FOOD STATIONS
        # — Produtos específicos (Copa 2026): ALBUM, FIGURINHAS (sozinhos)
        # NOTA: ALBUM + FIGURINHAS no mesmo cluster cai no bookmark
        #       TALOS_ALBUM_FIGURINHAS_COPA (regra prévia, antes do fallback).
        if _tem_album and _tem_figurinha:
            # Copa 2026 — ÁLBUM E FIGURINHA no mesmo cluster: OR de wildcards
            # (o motor já aceita lista — selecionar_wildcards_or). Antes só o
            # ÁLBUM era emitido e as figurinhas ficavam de fora da base.
            filtros["_wildcard_Produto"] = ["*286764*", "*286765*"]
        elif _tem_album:
            # Copa 2026 — wildcard no campo Produto pelo código único do item.
            # 286764 = ALBUM COPA 2026 PANINI
            filtros["_wildcard_Produto"] = "*286764*"
        elif _tem_figurinha:
            # Copa 2026 — wildcard no campo Produto pelo código único do item.
            # 286765 = FIGURINHA ADESIVA COPA 2026 PANINI
            filtros["_wildcard_Produto"] = "*286765*"
        elif "MERCEARIA" in c:
            # MERCEARIA — aplicado sempre, inclusive em campanhas GRANBON.
            # O wildcard GRANBON opera sobre a base de MERCEARIA, não sobre toda a base.
            filtros["Nome Departamento"] = ["MERCEARIA"]
        elif _tem_acougue:
            filtros["Nome Departamento"] = ["ACOUGUE"]
        elif _tem_limpeza:
            filtros["Nome Departamento"] = ["LIMPEZA"]
        elif any(x in c for x in ["FRIOS", "LATICINIOS", "LATICÍNIOS", "LATICIONIOS"]):
            filtros["Nome Departamento"] = ["FRIOS & LATICINIOS"]
        elif "BEBIDAS" in c and not _tem_bebidas:
            # "BEBIDAS" sozinho (sem ALCOOLICAS explícito) → departamento BEBIDAS,
            # que já contém todas as bebidas. Quando o cluster pede só ALCOOLICAS,
            # a regra acima (bookmark TALOS_BEBIDAS_ALCOOLICAS) já tratou.
            filtros["Nome Departamento"] = ["BEBIDAS"]
        elif "PEIXARIA" in c or "PEIXE" in c or "PEIXES" in c:
            filtros["Nome Departamento"] = ["PEIXARIA"]
        elif any(x in c for x in ["FOOD STATIONS", "FOOD STATION", "LANCHONETE", "LANCHONETES"]):
            filtros["Nome Departamento"] = ["FOOD STATIONS"]
        elif "SORVETE" in c or "SORVETES" in c:
            # SORVETE é uma SEÇÃO (não departamento) — filtra Nome Secao
            filtros["Nome Secao"] = ["SORVETE"]
        elif any(x in c for x in ["ENERGÉTICOS","ENERGETICOS","ENERGÉTICO","ENERGETICO"]):
            # ENERGÉTICOS é uma SEÇÃO (não departamento) — filtra Nome Secao
            filtros["Nome Secao"] = ["ENERG. & ISOTONICOS"]
        elif "CONVENIÊNCIA" in c or "CONVENIENCIA" in c:
            # CONVENIENCIA é uma SEÇÃO (não departamento) — filtra Nome Secao
            filtros["Nome Secao"] = ["CONVENIENCIA"]

    # GRANBON: wildcard no campo Produto (campo real: "Produto" em PARCEIRO_PRODUTO)
    # Cobre tanto "COMPRADORES DE GRANBON" quanto "NÃO COMPRARAM GRANBON"
    if "GRANBON" in c:
        # ACUMULA em vez de sobrescrever: cluster com GRANBON + outro wildcard
        # (ex.: ÁLBUM) vira OR de padrões — antes o GRANBON apagava o anterior.
        _wc = filtros.get("_wildcard_Produto")
        if _wc:
            _lista = _wc if isinstance(_wc, list) else [_wc]
            filtros["_wildcard_Produto"] = _lista + ["*GRANBON*"]
        else:
            filtros["_wildcard_Produto"] = "*GRANBON*"
        if negacao:
            # NÃO COMPRARAM GRANBON → seleciona GRANBON + SelectAlternativa
            filtros["_alternativa_pos_wildcard"] = "Produto"

    # Regra 5 — Alto Grau (seleção dinâmica feita pelo selecionar_alto_grau em processar_campanha)
    if "ALTO GRAU" in c:
        filtros["_alto_grau_canal"] = canal  # sinaliza para o loop principal

    # Regra 6 — Churn
    if _re.search(r"\bATIVOS?\b", c):
        # Clientes ativos = Novo + Recorrente + Recuperado (qNums 0, 1, 2)
        # \b evita falso-positivo por substring: "INATIVOS" contém "ATIVOS" mas é
        # o público OPOSTO — não deve acionar esta regra.
        filtros["Churn Cli Rede"] = ["Novo", "Recorrente", "Recuperado"]
    elif any(x in c for x in ["RISCO DE PERDER","RISCO DE PERDA"]):
        filtros["Churn Cli Rede"] = ["Risco de Perda", "Alto Risco de Perda"]
    elif any(x in c for x in ["RECORRENTES","RECORRENTE"]):
        filtros["Churn Cli Rede"] = ["Recorrente"]
    elif any(x in c for x in ["RECUPERADOS","RECUPERADO"]):
        filtros["Churn Cli Rede"] = ["Recuperado"]
    elif any(x in c for x in ["CLIENTES PERDIDOS","CLIENTES PERDIDAS"]):
        filtros["Churn Cli Rede"] = ["Perdido"]
    elif "CLIENTES NOVOS" in c or "NOVO CLIENTE" in c:
        filtros["Churn Cli Rede"] = ["Novo"]

    # Regra 7 — Atacado
    if "ATACADO" in c:
        filtros["Tipo Compra"] = ["Atacado"]

    # Regra 8 — Bases externas (processo manual — Talos sinaliza e pula)
    BASES_EXTERNAS = [
        "CORRIDA BV", "CORRIDA BOA VISTA",
        "PARTICIPANTES CORRIDA", "INSCRITOS CORRIDA",
        "PATROCINADORES CORRIDA",
        "BASE DESAFIO",
    ]
    if any(x in c for x in BASES_EXTERNAS):
        filtros["_base_externa"] = True

    # Regra 9 — Cadastro completo / incompleto (campos opcionais preenchidos do cliente)
    # Campo 'Campos Op Preenc Cli' (rótulo no Qlik: "Campos Op. Preenc. Cli.").
    #  • COMPLETO   → seleciona a opção que reúne TODOS os campos.
    #  • INCOMPLETO → seleciona a opção completa e aplica SelectAlternative (inverte →
    #                 fica com TODAS as outras opções = cadastros incompletos). O sufixo
    #                 '_alternativa' aciona esse comportamento no laço de aplicação.
    # Variações via regex: CADASTRO/CADASTRADO/CADASTRADOS/CADASTROS + (IN)COMPLETO/A.
    # Checa INCOMPLET primeiro (garante que não caia no ramo COMPLET por engano).
    # Valor capturado exatamente do Qlik ('Gênero', 'Nº' e espaço duplo em 'CEP,  End').
    if _re.search(r"CADASTR\w*\s+INCOMPLET", c):
        filtros[CAMPO_PREENC_CLI + "_alternativa"] = [PREENC_CADASTRO_COMPLETO]
    elif _re.search(r"CADASTR\w*\s+COMPLET", c):
        filtros[CAMPO_PREENC_CLI] = [PREENC_CADASTRO_COMPLETO]

    return filtros


# ═══════════════════════════════════════════════════════════════════════════════
#  PARTE 4 — MONDAY (idêntico ao Plano C)
# ═══════════════════════════════════════════════════════════════════════════════

class MondayBloqueado(RuntimeError):
    """Monday bloqueou a API temporariamente (rate limit / complexidade)."""


def _monday_bloqueio(errs) -> bool:
    """Detecta erro transitório de rate limit / bloqueio temporário no corpo GraphQL."""
    if not errs:
        return False
    texto = json.dumps(errs).upper()
    return any(m in texto for m in (
        "API_TEMPORARILY_BLOCKED", "TEMPORARILY BLOCKED", "RATE_LIMIT", "RATE LIMIT",
        "COMPLEXITY", "MINUTE_RATE_LIMIT", "TOO MANY"))


_MSG_BLOQUEIO = ("Monday bloqueou a API temporariamente (limite de uso/complexidade). "
                 "Isso passa sozinho — aguarde ~15–30 min sem disparar operações pesadas "
                 "e tente de novo. Não é problema do seu token.")


def monday_query(query: str, variables: dict = None,
                 _max_tentativas: int = 4, _timeout: int = 60) -> dict:
    """
    Executa uma query GraphQL no Monday com retry automático:
      • timeout/conexão de rede → backoff curto (5/10/15s);
      • HTTP 429 e bloqueio temporário (API_TEMPORARILY_BLOCKED/rate/complexity) →
        backoff MODERADO (15s, 30s) por poucas tentativas — insistir demais só
        prolonga o bloqueio; se persistir, levanta MondayBloqueado com orientação.
    """
    headers = {"Authorization": MONDAY_API_TOKEN, "Content-Type": "application/json",
               "API-Version": "2024-01"}
    payload = {"query": query}
    if variables:
        payload["variables"] = variables

    ultimo_erro = None
    bloqueado = False
    for tentativa in range(1, _max_tentativas + 1):
        try:
            r = requests.post(API_URL, json=payload, headers=headers, timeout=_timeout)
            # 429: rate limit no nível HTTP — respeita Retry-After se houver
            if r.status_code == 429:
                bloqueado = True
                espera = int(r.headers.get("Retry-After") or 0) or (15 * tentativa)
                log.warning("⚠️  Monday rate-limit HTTP 429 (tentativa %d/%d) — aguardando %ds...",
                            tentativa, _max_tentativas, espera)
                time.sleep(espera)
                continue
            r.raise_for_status()
            data = r.json()
            # HTTP 200 com erro de bloqueio no CORPO (caso do API_TEMPORARILY_BLOCKED)
            if _monday_bloqueio(data.get("errors")):
                bloqueado = True
                ultimo_erro = data["errors"]
                espera = 15 * tentativa
                log.warning("⚠️  Monday bloqueou temporariamente (tentativa %d/%d) — "
                            "aguardando %ds antes de tentar de novo...",
                            tentativa, _max_tentativas, espera)
                time.sleep(espera)
                continue
            return data
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as e:
            ultimo_erro = e
            espera = 5 * tentativa          # 5s, 10s, 15s
            log.warning(
                "⚠️  Monday API timeout (tentativa %d/%d) — aguardando %ds antes de tentar novamente...",
                tentativa, _max_tentativas, espera
            )
            time.sleep(espera)
        except requests.exceptions.HTTPError as e:
            ultimo_erro = e
            time.sleep(5 * tentativa)

    if bloqueado:
        log.error("❌ %s", _MSG_BLOQUEIO)
        raise MondayBloqueado(_MSG_BLOQUEIO)
    raise RuntimeError(
        f"Monday API indisponível após {_max_tentativas} tentativas: {ultimo_erro}"
    )


def buscar_campanhas_planejadas() -> list:
    """
    Busca TODOS os itens do board e filtra em Python pelo status PLANEJADO CRM.
    Mais robusto que filtrar via query_params (que pode falhar silenciosamente
    dependendo da versão da API Monday).
    Suporta paginação automática via cursor.
    """
    query = """
    query($boardId: ID!, $cursor: String) {
      boards(ids: [$boardId]) {
        items_page(limit: 500, cursor: $cursor) {
          cursor
          items {
            id name
            group { id title }
            column_values {
              id text value
            }
          }
        }
      }
    }
    """
    todos_items = []
    cursor = None

    while True:
        variables = {"boardId": BOARD_ID}
        if cursor:
            variables["cursor"] = cursor

        data = monday_query(query, variables)
        board = data.get("data", {}).get("boards", [{}])[0]
        page  = board.get("items_page", {})
        items = page.get("items", [])
        todos_items.extend(items)

        cursor = page.get("cursor")
        if not cursor or not items:
            break  # sem mais páginas

    log.info("   Monday: %d item(s) lido(s) no total", len(todos_items))

    campanhas = []
    for item in todos_items:
        cols = {c["id"]: c for c in item.get("column_values", [])}

        # Filtrar pelo status PLANEJADO CRM (texto ou índice 7)
        status_text  = cols.get(COL_STATUS, {}).get("text", "") or ""
        status_value = cols.get(COL_STATUS, {}).get("value", "") or ""
        eh_planejado = (
            STATUS_PLANEJADO.upper() in status_text.upper()
            or '"index":7' in status_value
            or '"index": 7' in status_value
        )
        if not eh_planejado:
            continue

        campanhas.append({
            "id":         item["id"],
            "nome":       item.get("name", ""),
            "grupo":      item.get("group", {}).get("title", ""),
            "canal":      cols.get(COL_CANAL,      {}).get("text", ""),
            "cluster":    cols.get(COL_CLUSTER,    {}).get("text", ""),
            "referencia": cols.get(COL_REFERENCIA, {}).get("text", "") or "",
            "data":       cols.get(COL_DATA,       {}).get("text", ""),
            "hora":       cols.get(COL_HORA,       {}).get("text", ""),
            "mensagem":   cols.get(COL_MENSAGEM,   {}).get("text", ""),
        })

    return campanhas


def _item_para_fila(item: dict) -> "dict | None":
    """Converte um item do Monday no dict da fila. Retorna None se o status não
    for PLANEJADO CRM nem BASE ANALISADA (ignora ENVIADO e demais)."""
    cols = {c["id"]: c for c in item.get("column_values", [])}
    s_up = (cols.get(COL_STATUS, {}).get("text", "") or "").upper()
    if STATUS_PLANEJADO.upper() in s_up:
        status_crm = STATUS_PLANEJADO
    elif STATUS_BASE_ANALIS.upper() in s_up:
        status_crm = STATUS_BASE_ANALIS
    else:
        return None
    return {
        "id":         item["id"],
        "nome":       item.get("name", ""),
        "grupo":      item.get("group", {}).get("title", ""),
        "canal":      cols.get(COL_CANAL,      {}).get("text", ""),
        "cluster":    cols.get(COL_CLUSTER,    {}).get("text", ""),
        "referencia": cols.get(COL_REFERENCIA, {}).get("text", "") or "",
        "data":       cols.get(COL_DATA,       {}).get("text", ""),
        "hora":       cols.get(COL_HORA,       {}).get("text", ""),
        "mensagem":   cols.get(COL_MENSAGEM,   {}).get("text", ""),
        "volume":     cols.get(COL_VOLUME,     {}).get("text", "") or "",
        "status_crm": status_crm,
    }


# Campos lidos de cada item na fila (mesma seleção nas duas queries)
_FILA_ITEM_FIELDS = "id name group { id title } column_values { id text value }"


def buscar_campanhas_fila(dias_antes: int = 15, dias_depois: int = 15) -> list[dict]:
    """
    Busca a fila de trabalho: itens PLANEJADO CRM **ou** BASE ANALISADA.
    Filtra no SERVIDOR pela Data do disparo numa janela [hoje-dias_antes,
    hoje+dias_depois] — muito mais rápido que varrer o board inteiro. Se o filtro
    por data falhar (ex.: mudança na API), cai no fallback de board completo.
    Itens SEM data preenchida NÃO entram na janela (campanha sem data de disparo
    não está pronta na fila operacional).
    """
    from datetime import date, timedelta
    hoje  = date.today()
    d_ini = (hoje - timedelta(days=dias_antes)).isoformat()
    d_fim = (hoje + timedelta(days=dias_depois)).isoformat()

    q_inicial = ("""
    query($boardId: ID!) {
      boards(ids: [$boardId]) {
        items_page(limit: 500, query_params: {rules: [{column_id: "%s",
                   compare_value: ["%s", "%s"], operator: between}]}) {
          cursor items { %s }
        }
      }
    }""" % (COL_DATA, d_ini, d_fim, _FILA_ITEM_FIELDS))
    q_cursor = ("""
    query($boardId: ID!, $cursor: String) {
      boards(ids: [$boardId]) {
        items_page(limit: 500, cursor: $cursor) { cursor items { %s } }
      }
    }""" % _FILA_ITEM_FIELDS)

    try:
        todos_items: list = []
        data = monday_query(q_inicial, {"boardId": BOARD_ID})
        if data.get("errors"):
            raise RuntimeError(data["errors"])
        page = (data.get("data") or {}).get("boards", [{}])[0].get("items_page", {})
        todos_items.extend(page.get("items", []))
        cursor = page.get("cursor")
        while cursor:                       # raro nessa janela, mas robusto
            data = monday_query(q_cursor, {"boardId": BOARD_ID, "cursor": cursor})
            page = (data.get("data") or {}).get("boards", [{}])[0].get("items_page", {})
            its  = page.get("items", [])
            todos_items.extend(its)
            cursor = page.get("cursor")
            if not its:
                break
        log.info("   Monday: %d item(s) na janela %s a %s (±%d/±%d dias)",
                 len(todos_items), d_ini, d_fim, dias_antes, dias_depois)
    except Exception as e:
        log.warning("⚠️  Filtro por data falhou (%s) — varrendo o board completo.", e)
        return _buscar_fila_completa()

    return [c for c in (_item_para_fila(i) for i in todos_items) if c]


def _buscar_fila_completa() -> list[dict]:
    """Fallback: varre o board INTEIRO (paginado) e filtra por status em Python."""
    query = ("""
    query($boardId: ID!, $cursor: String) {
      boards(ids: [$boardId]) {
        items_page(limit: 500, cursor: $cursor) { cursor items { %s } }
      }
    }""" % _FILA_ITEM_FIELDS)
    todos_items: list = []
    cursor = None
    while True:
        variables = {"boardId": BOARD_ID}
        if cursor:
            variables["cursor"] = cursor
        data  = monday_query(query, variables)
        page  = (data.get("data") or {}).get("boards", [{}])[0].get("items_page", {})
        items = page.get("items", [])
        todos_items.extend(items)
        cursor = page.get("cursor")
        if not cursor or not items:
            break
    log.info("   Monday: %d item(s) lido(s) no total (board completo)", len(todos_items))
    return [c for c in (_item_para_fila(i) for i in todos_items) if c]


def buscar_campanha_por_id(item_id: str) -> dict | None:
    """
    Busca um item específico do Monday pelo ID, ignorando o filtro de status.
    Usado com --forcar para processar campanhas fora do status PLANEJADO CRM.
    """
    query = """
    query($ids: [ID!]!) {
      items(ids: $ids) {
        id name
        group { id title }
        column_values { id text value }
      }
    }
    """
    data  = monday_query(query, {"ids": [item_id]})
    items = data.get("data", {}).get("items", [])
    if not items:
        return None

    item = items[0]
    cols = {c["id"]: c for c in item.get("column_values", [])}
    return {
        "id":         item["id"],
        "nome":       item.get("name", ""),
        "grupo":      item.get("group", {}).get("title", ""),
        "canal":      cols.get(COL_CANAL,      {}).get("text", ""),
        "cluster":    cols.get(COL_CLUSTER,    {}).get("text", ""),
        "referencia": cols.get(COL_REFERENCIA, {}).get("text", "") or "",
        "data":       cols.get(COL_DATA,       {}).get("text", ""),
        "hora":       cols.get(COL_HORA,       {}).get("text", ""),
        "mensagem":   cols.get(COL_MENSAGEM,   {}).get("text", ""),
    }


def buscar_campanhas_para_agendar() -> list[dict]:
    """
    Busca campanhas com status BASE ANALISADA e canal PUSH no Monday.
    Essas são as campanhas já processadas pelo Qlik que aguardam agendamento no CMS.
    Usado pelo fluxo --agendar.
    """
    query_pag = """
    query($board: ID!, $limit: Int!, $cursor: String) {
      boards(ids: [$board]) {
        items_page(limit: $limit, cursor: $cursor) {
          cursor
          items {
            id name
            group { id title }
            column_values { id text value }
          }
        }
      }
    }
    """
    todos_items: list = []
    cursor = None
    while True:
        params: dict = {"board": BOARD_ID, "limit": 100}
        if cursor:
            params["cursor"] = cursor
        data   = monday_query(query_pag, params)
        pg     = data.get("data", {}).get("boards", [{}])[0].get("items_page", {})
        items  = pg.get("items", [])
        todos_items.extend(items)
        cursor = pg.get("cursor")
        if not cursor or not items:
            break

    campanhas = []
    for item in todos_items:
        cols = {c["id"]: c for c in item.get("column_values", [])}

        # Filtro 1: status BASE ANALISADA
        status_text = cols.get(COL_STATUS, {}).get("text", "") or ""
        if STATUS_BASE_ANALIS.upper() not in status_text.upper():
            continue

        # Filtro 2: canal PUSH
        canal = cols.get(COL_CANAL, {}).get("text", "") or ""
        if canal.strip().upper() != "PUSH":
            continue

        campanhas.append({
            "id":         item["id"],
            "nome":       item.get("name", ""),
            "grupo":      item.get("group", {}).get("title", ""),
            "canal":      canal,
            "cluster":    cols.get(COL_CLUSTER,    {}).get("text", ""),
            "referencia": cols.get(COL_REFERENCIA, {}).get("text", "") or "",
            "data":       cols.get(COL_DATA,       {}).get("text", ""),
            "hora":       cols.get(COL_HORA,       {}).get("text", ""),
            "mensagem":   cols.get(COL_MENSAGEM,   {}).get("text", ""),
        })

    log.info("   Monday: %d campanha(s) BASE ANALISADA + PUSH encontrada(s).", len(campanhas))
    return campanhas


def _ascii_seguro(texto: str) -> str:
    """
    Converte para ASCII seguro o que vai para o eMercado (nome da campanha,
    nome da audiência, nome do arquivo). O eMercado REJEITA silenciosamente
    certos caracteres (— · ª, acentos): a audiência nem é criada e a lista fica
    vazia (visto no screenshot sms_3_audiencia_falha). Remove acentos, troca
    pontuação não-ASCII por espaço e colapsa espaços. Mantém dígitos (o ID Monday
    sobrevive — é por ele que casamos a linha da audiência).
    """
    import unicodedata
    import re as _re
    t = unicodedata.normalize("NFKD", texto or "")
    t = t.encode("ascii", "ignore").decode("ascii")   # derruba acentos e símbolos
    t = _re.sub(r"[^A-Za-z0-9 _.\-]", " ", t)          # só alfanumérico + espaço _ . -
    t = _re.sub(r"\s+", " ", t).strip()
    return t


def montar_referencia(campanha: dict, sanitizar: bool = True) -> str:
    """
    Monta o nome de referência da campanha a partir das colunas do Monday,
    replicando a fórmula (2026-07): {Data} - {Canal} - {Rede} - {Name} - {ID}.
    O texto da Base Cluster foi REMOVIDO do nome — deixava o nome longo demais
    e atrapalhava o download das bases. O ID (11+ dígitos) segue no fim, então
    a Hipátia/agendamento continuam identificando o item pelo nome do arquivo.
    """
    partes = [
        campanha.get("data", ""),
        campanha.get("canal", ""),
        campanha.get("grupo", ""),
        campanha.get("nome", ""),
        campanha.get("id", ""),
    ]
    ref = " - ".join(p for p in partes if p)
    if sanitizar:
        # Remover caracteres inválidos em nomes de arquivo Windows
        for ch in r'\/:*?"<>|':
            ref = ref.replace(ch, "_")
    return ref[:200]  # limite de segurança para paths longos


def monday_upload_arquivo(item_id: str, caminho: Path):
    """
    Faz upload do arquivo Excel na coluna Arquivos (file_mksycwpy) do Monday.
    Usa multipart/form-data conforme exigido pela API de arquivos do Monday.
    """
    log.info("📎 Fazendo upload do arquivo no Monday...")
    query = """
    mutation add_file($file: File!) {
      add_file_to_column(
        item_id: %s,
        column_id: "%s",
        file: $file
      ) { id }
    }
    """ % (item_id, COL_ARQUIVOS)

    headers = {
        "Authorization": MONDAY_API_TOKEN,
        "API-Version": "2024-01",
    }
    try:
        with open(caminho, "rb") as f:
            response = requests.post(
                "https://api.monday.com/v2/file",
                headers=headers,
                files={
                    "variables[file]": (caminho.name, f, "text/csv"),
                },
                data={"query": query},
                timeout=120,
            )
        response.raise_for_status()
        resultado = response.json()
        if resultado.get("errors"):
            # Erro GraphQL = arquivo NÃO anexado. Retornar True aqui marcava a
            # campanha como BASE ANALISADA sem base — e o agendamento quebrava depois.
            log.error("❌ Upload recusado pelo Monday: %s", resultado["errors"])
            return False
        log.info("✅ Arquivo enviado ao Monday com sucesso")
        return True
    except Exception as e:
        log.error("❌ Erro no upload: %s", e)
        return False


def _monday_change_column(item_id: str, col: str, val, descricao: str) -> bool:
    """change_column_value com checagem de `errors` (o Monday devolve HTTP 200 com
    errors em rate-limit/valor recusado — antes a falha era silenciosa) e retry."""
    query = """
    mutation($board: ID!, $item: ID!, $col: String!, $val: JSON!) {
      change_column_value(board_id:$board, item_id:$item, column_id:$col, value:$val) { id }
    }
    """
    for tentativa in range(1, 4):
        r = monday_query(query, {"board": BOARD_ID, "item": item_id,
                                 "col": col, "val": val})
        if not r.get("errors"):
            return True
        log.warning("⚠️  Monday recusou %s (tentativa %d/3): %s",
                    descricao, tentativa, r["errors"])
        time.sleep(5 * tentativa)
    log.error("❌ Monday: %s NÃO atualizado no item %s após 3 tentativas.", descricao, item_id)
    return False


def monday_atualizar_volume(item_id: str, volume: int):
    if _monday_change_column(item_id, COL_VOLUME, json.dumps(volume), "volume"):
        log.info("📊 Volume atualizado no Monday: %d", volume)


def monday_atualizar_status(item_id: str, label: str = STATUS_BASE_ANALIS):
    if _monday_change_column(item_id, COL_STATUS, json.dumps({"label": label}),
                             f"status '{label}'"):
        log.info("✅ Status atualizado para '%s'", label)


def monday_criar_update(item_id: str, body: str) -> None:
    """Posta um update (comentário) no item Monday com o resumo do processamento."""
    query = """
    mutation($itemId: ID!, $body: String!) {
      create_update(item_id: $itemId, body: $body) { id }
    }
    """
    try:
        resultado = monday_query(query, {"itemId": item_id, "body": body})
        if resultado.get("errors"):
            log.warning("⚠️  Erro ao criar update Monday: %s", resultado["errors"])
        else:
            uid = (resultado.get("data", {})
                            .get("create_update", {})
                            .get("id", "?"))
            log.info("📝 Update Monday criado (id: %s)", uid)
    except Exception as e:
        log.warning("⚠️  Falha ao postar update Monday: %s", e)


def monday_baixar_arquivo_campanha(item_id: str,
                                   extensoes: tuple = (".csv",)) -> "Path | None":
    """
    Baixa o anexo mais recente da coluna Arquivos do item Monday que case com
    `extensoes` (default: só .csv — comportamento original). A Hipátia usa
    (".csv", ".xlsx", ".xls") para o relatório de entrega do WTP API.
    Retorna o Path do arquivo salvo em PASTA_BASE, ou None se falhar.
    """
    query = """
    query($ids: [ID!]!) {
      items(ids: $ids) {
        assets { id name public_url }
      }
    }
    """
    try:
        data   = monday_query(query, {"ids": [item_id]})
        assets = data.get("data", {}).get("items", [{}])[0].get("assets", [])
    except Exception as e:
        log.error("❌ Monday: erro ao buscar assets do item %s — %s", item_id, e)
        return None

    csvs = [a for a in assets if a.get("name", "").lower().endswith(tuple(extensoes))]
    if not csvs:
        log.warning("⚠️  Monday: nenhum anexo %s encontrado nos assets do item %s",
                    "/".join(extensoes), item_id)
        return None

    # id do asset é sequencial no Monday — max(id) = mais recente. A ORDEM da lista
    # não é garantida: item reprocessado (2 CSVs) podia agendar com a base antiga.
    asset = max(csvs, key=lambda a: int(a.get("id") or 0))
    nome  = asset.get("name", f"campanha_{item_id}.csv")
    url   = asset.get("public_url", "")

    if not url:
        log.error("❌ Monday: public_url vazio para o asset '%s'", nome)
        return None

    log.info("📥 Baixando CSV do Monday: %s", nome)
    PASTA_BASE.mkdir(parents=True, exist_ok=True)
    destino = PASTA_BASE / nome

    # Download em STREAMING: o timeout passa a valer por leitura de socket, não
    # pelo corpo inteiro. Assim bases grandes baixam aos poucos sem estourar um
    # único timeout de 60s. Com retry e backoff para quedas transitórias do S3.
    # public_url do Monday é URL pré-assinada do S3 — NÃO enviar Authorization
    # (a assinatura AWS já está nos query params; um header extra causa 400).
    _max_tentativas = 3
    for tentativa in range(1, _max_tentativas + 1):
        try:
            with requests.get(url, stream=True, timeout=(30, 120)) as resp:
                resp.raise_for_status()
                total = 0
                with open(destino, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=1 << 16):
                        if chunk:
                            f.write(chunk)
                            total += len(chunk)
            log.info("   Salvo: %s (%d bytes)", destino.name, total)
            return destino
        except Exception as e:
            # limpa download parcial antes de retentar
            try:
                if destino.exists():
                    destino.unlink()
            except Exception:
                pass
            if tentativa < _max_tentativas:
                espera = 5 * tentativa
                log.warning("⚠️  Download falhou (tentativa %d/%d) — %s. Retentando em %ds...",
                            tentativa, _max_tentativas, e, espera)
                time.sleep(espera)
                # renova o public_url (URLs pré-assinadas podem expirar)
                try:
                    data2  = monday_query(query, {"ids": [item_id]})
                    assets2 = data2.get("data", {}).get("items", [{}])[0].get("assets", [])
                    csvs2 = [a for a in assets2
                             if a.get("name", "").lower().endswith(tuple(extensoes))]
                    if csvs2:
                        a2 = max(csvs2, key=lambda a: int(a.get("id") or 0))
                        if a2.get("public_url"):
                            url = a2["public_url"]
                except Exception:
                    pass
            else:
                log.error("❌ Monday: falha ao baixar '%s' após %d tentativas — %s",
                          nome, _max_tentativas, e)
                return None
    return None


def _montar_update_texto(
    campanha: dict,
    filtros: dict,
    total_final: int,
    n_fixos: int,
    n_removidos: int,
    alto_grau_aplicado: bool,
) -> str:
    """
    Monta o texto rico do update Monday pós-processamento do Talos.
    Publicado como comentário no item após extração bem-sucedida.
    """
    from datetime import timedelta

    agora    = datetime.now().strftime("%d/%m/%Y %H:%M")
    rede_key = campanha.get("grupo", "").upper()

    linhas: list[str] = []
    linhas.append(f"🤖 TALOS — {agora}")
    linhas.append("")
    linhas.append(f"📊 Base extraída: {total_final:,} números".replace(",", "."))
    linhas.append("")
    linhas.append("✅ Filtros aplicados:")

    # Produto — bookmark ou fallback direto
    bkm_id = filtros.get("_bookmark_produto")
    if bkm_id:
        nome_bkm = next(
            (k.replace("TALOS_", "").replace("_", " ")
             for k, v in BOOKMARKS_PRODUTO.items() if v == bkm_id),
            bkm_id,
        )
        linhas.append(f"   🔖 Produto: {nome_bkm} (bookmark)")
    elif filtros.get("Nome Departamento"):
        linhas.append(f"   🏪 Departamento: {', '.join(filtros['Nome Departamento'])}")
    elif filtros.get("Nome Secao"):
        linhas.append(f"   🏪 Seção: {', '.join(filtros['Nome Secao'])}")
    elif filtros.get("_wildcard_Produto"):
        wc = filtros["_wildcard_Produto"]
        linhas.append(f"   🔍 Produto (wildcard): {wc}")

    # GRANBON negado
    if filtros.get("_alternativa_pos_wildcard"):
        linhas.append("   🔄 Modo: NÃO compradores (SelectAlternativa aplicado)")

    # Identificação
    cc = filtros.get("Cliente Cadastrado", ["Sim"])
    if cc == ["Sim"]:
        linhas.append("   👤 Clientes cadastrados")
    elif cc == ["Não"]:
        linhas.append("   👤 Clientes não cadastrados")
    else:
        linhas.append("   👤 Todos os clientes identificados (Sim + Não)")

    # Rede ou Loja
    if filtros.get("Rede Preferida"):
        linhas.append(f"   🌐 Rede: {', '.join(filtros['Rede Preferida'])}")
    elif filtros.get("Loja Preferida"):
        linhas.append(f"   🏬 Loja: {', '.join(filtros['Loja Preferida'])}")

    # Período por Data Mov
    if filtros.get("dias_data_mov"):
        n_dias  = filtros["dias_data_mov"]
        hoje    = date.today()
        inicio  = hoje - timedelta(days=n_dias)
        n_meses = n_dias // 30
        if n_dias % 30 == 0 and n_meses > 0:
            legenda = f"{n_meses} {'mês' if n_meses == 1 else 'meses'}"
        else:
            legenda = f"{n_dias} dias"
        linhas.append(
            f"   📅 Período: últimos {legenda} "
            f"({inicio.strftime('%d/%m/%Y')} → {hoje.strftime('%d/%m/%Y')})"
        )
    elif filtros.get("dias_sem_compra"):
        linhas.append(
            f"   📅 Inativos: sem compras há ≥ {filtros['dias_sem_compra']} dias"
        )

    # Churn
    if filtros.get("Churn Cli Rede"):
        linhas.append(f"   📉 Churn: {', '.join(filtros['Churn Cli Rede'])}")

    # Tipo de compra
    if filtros.get("Tipo Compra"):
        linhas.append(f"   🛒 Tipo de compra: {', '.join(filtros['Tipo Compra'])}")

    # Grau explícito no cluster (quando não é automático)
    if filtros.get("Grau Fidelidade Cli Rede"):
        linhas.append(
            f"   🏆 Grau (explícito): {', '.join(filtros['Grau Fidelidade Cli Rede'])}"
        )

    linhas.append("")

    # Alto Grau automático
    if alto_grau_aplicado:
        linhas.append("🏆 Alto Grau: aplicado (volume excedeu limite do canal)")
    else:
        linhas.append("🏆 Alto Grau: não necessário")

    # Blacklist e fixos
    if n_removidos:
        linhas.append(f"🚫 Blacklist: {n_removidos} número(s) removido(s)")
    if n_fixos:
        linhas.append(f"📌 Fixos {rede_key}: +{n_fixos} adicionados")

    return "\n".join(linhas)


# ─── CMS Zeuss — Agendamento via Playwright ───────────────────────────────────

async def _cms_selecionar_dropdown(page, label: str, opcao: str) -> None:
    """
    Seleciona opção em dropdown Chakra UI (renderizado como <select> nativo).
    Estratégia 1: <select> imediatamente após o texto do label (xpath following).
    Estratégia 2: posição ordinal dos selects na página (ordem visual confirmada).
    """
    log.info("   CMS: dropdown [%s] -> '%s'", label, opcao)

    # Ordem visual dos dropdowns no formulário de Agendamento (confirmada via screenshot)
    _ORDEM = {
        "Parceiro":         0,
        "Rede":             1,
        "Tipo de mensagem": 2,
        "Tipo de operação": 3,
        "Tipo de envio":    4,
    }

    # Estratégia 1 — <select> nativo seguinte ao texto do label
    try:
        sel = page.locator(f'text="{label}"').locator("xpath=following::select[1]")
        await sel.select_option(label=opcao, timeout=5000)
        log.info("   CMS: '%s' selecionado (estratégia label→select).", opcao)
        return
    except Exception:
        pass

    # Estratégia 2 — posição ordinal
    idx = _ORDEM.get(label)
    if idx is not None:
        try:
            await page.locator("select").nth(idx).select_option(label=opcao, timeout=5000)
            log.info("   CMS: '%s' selecionado (estratégia nth=%d).", opcao, idx)
            return
        except Exception:
            pass

    raise RuntimeError(f"CMS: não foi possível selecionar '{opcao}' no dropdown '{label}'")


def _contar_linhas_csv(csv_path, fallback=""):
    """Linhas de dados do CSV (sem cabeçalho) — volume do comprovante `_envio`."""
    try:
        with open(csv_path, encoding="utf-8", errors="ignore") as f:
            return max(0, sum(1 for _ in f) - 1)
    except Exception:
        return fallback


async def cms_agendar_mensagem(campanha: dict, csv_path: Path) -> bool:
    """
    Agenda a mensagem de campanha no CMS Zeuss via Playwright.

    Preenche automaticamente o formulário em:
        cms.zeussapp.com.br/messages/schedule

    Campos preenchidos:
        Parceiro         → "Nova Era" (fixo)
        Rede             → mapeado de campanha["grupo"] via CMS_REDE_MAP
        Tipo de mensagem → "Dica Zeuss" (fixo)
        Tipo de operação → "Msg Avulsa" (fixo)
        Tipo de envio    → "push" (fixo)
        Data             → campanha["data"]   (Monday: coluna "Data do disparo")
        Hora             → campanha["hora"]   (Monday: coluna "Hora do disparo")
        Mensagem         → campanha["mensagem"] (Monday: coluna "Mensagem")
        Base             → csv_path (arquivo local gerado pelo TALOS)

    Pré-requisitos:
        pip install playwright
        playwright install chromium
        Variáveis de ambiente: CMS_USER, CMS_PASSWORD
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.error(
            "❌ Playwright não instalado. Execute:\n"
            "   pip install playwright\n"
            "   playwright install chromium"
        )
        return False

    grupo    = campanha.get("grupo", "").upper()
    rede_cms = CMS_REDE_MAP.get(grupo)
    data     = campanha.get("data", "").strip()
    hora     = campanha.get("hora", "").strip()
    mensagem = campanha.get("mensagem", "").strip()

    # Validações
    if not rede_cms:
        log.warning("⚠️  CMS: grupo '%s' não mapeado em CMS_REDE_MAP. Agendamento ignorado.", grupo)
        return False
    if not mensagem:
        log.warning("⚠️  CMS: coluna Mensagem vazia na campanha. Agendamento ignorado.")
        return False
    if not data:
        log.warning("⚠️  CMS: coluna Data do disparo vazia na campanha. Agendamento ignorado.")
        return False
    if not hora:
        log.warning("⚠️  CMS: coluna Hora do disparo vazia na campanha. Agendamento ignorado.")
        return False
    if not CMS_USER or not CMS_PASSWORD:
        log.error("❌ CMS: defina as variáveis de ambiente CMS_USER e CMS_PASSWORD.")
        return False
    if not csv_path.exists():
        log.error("❌ CMS: arquivo CSV não encontrado: %s", csv_path)
        return False

    # Monday retorna a data como "YYYY-MM-DD"; garantir esse formato para inputs nativos
    # e converter para "DD/MM/YYYY" como fallback para pickers customizados
    try:
        dt_obj   = datetime.strptime(data, "%Y-%m-%d")
        data_iso = dt_obj.strftime("%Y-%m-%d")   # para input type="date"
        data_br  = dt_obj.strftime("%d/%m/%Y")   # para pickers customizados BR
    except ValueError:
        data_iso = data
        data_br  = data

    # Monday retorna hora em formato 12h AM/PM (ex: "05:00 PM").
    # Converter para 24h (ex: "17:00") para compatibilidade com inputs de hora.
    try:
        hora = datetime.strptime(hora, "%I:%M %p").strftime("%H:%M")
    except ValueError:
        pass  # já está em 24h ou formato desconhecido — usar como veio

    log.info("🌐 CMS: iniciando agendamento...")
    log.info("   Rede: %s | Data: %s | Hora: %s", rede_cms, data_br, hora)
    log.info("   Mensagem: %s...", mensagem[:60])
    log.info("   Base: %s", csv_path.name)

    # Comprovante do que será inserido no CMS — guardado na própria campanha
    # (lido pelo app para o Histórico detalhado).
    vol_base = _contar_linhas_csv(csv_path, fallback=campanha.get("volume", ""))
    campanha["_envio"] = {
        "canal":         "PUSH",
        "parceiro":      "Nova Era",
        "rede":          rede_cms,
        "tipo_mensagem": "Dica Zeuss",
        "tipo_operacao": "Msg Avulsa",
        "tipo_envio":    "push",
        "data":          data_br,
        "hora":          hora,
        "mensagem":      mensagem,
        "base":          csv_path.name,
        "volume":        vol_base,
    }

    async with async_playwright() as pw:
        # ── Estratégia de conexão ───────────────────────────────────────────────
        # Prioridade 1: conectar ao Chrome já aberto (porta 9222 — mesmo usado pelo Qlik).
        #               A sessão do CMS já está ativa: sem necessidade de login.
        # Prioridade 2: lançar novo Chrome com perfil do usuário via channel="chrome".
        browser          = None
        ctx              = None
        via_cdp          = False

        try:
            browser = await pw.chromium.connect_over_cdp(
                "http://localhost:9222", timeout=30_000
            )
            ctx    = browser.contexts[0]
            via_cdp = True
            log.info("   CMS: conectado ao Chrome existente (CDP port 9222).")
        except Exception:
            log.info("   CMS: Chrome (9222) não encontrado — lançando nova instância.")
            browser = await pw.chromium.launch(channel="chrome", headless=False)
            ctx     = await browser.new_context()

        page = await ctx.new_page()
        page.set_default_timeout(15_000)

        try:
            # ── Abrir CMS ──────────────────────────────────────────────────────
            log.info("   CMS: abrindo CMS...")
            await page.goto(CMS_URL, wait_until="networkidle", timeout=30_000)
            log.info("   CMS: URL inicial: %s", page.url)

            # ── Login se necessário ────────────────────────────────────────────
            # Seletores confirmados via diagnóstico JS:
            #   id="email" (type=text, placeholder vazio) — Chakra UI
            #   id="password" (type=password, placeholder vazio)
            # Botão: "Entrar" (Chakra Button)
            if await page.locator("#email").is_visible():
                log.info("   CMS: tela de login detectada — efetuando login...")
                await page.fill("#email",    CMS_USER)
                await page.fill("#password", CMS_PASSWORD)
                await page.locator('button:has-text("Entrar")').click()
                await page.wait_for_load_state("networkidle", timeout=30_000)
                await page.wait_for_timeout(1000)
                log.info("   CMS: login realizado. URL: %s", page.url)
            else:
                log.info("   CMS: sessão já ativa.")

            # ── Navegar para Agendamento via menu lateral ───────────────────────
            log.info("   CMS: abrindo menu Mensagens > Agendamento...")
            try:
                # Tentar pelo texto exato do item de menu
                await page.locator("nav").get_by_text("Mensagens").click(timeout=8_000)
                await page.wait_for_timeout(500)
                await page.locator("nav").get_by_text("Agendamento").click(timeout=5_000)
                await page.wait_for_timeout(2000)
            except Exception:
                try:
                    # Fallback: qualquer elemento com o texto (fora da nav)
                    await page.get_by_text("Mensagens").first.click(timeout=5_000)
                    await page.wait_for_timeout(500)
                    await page.get_by_text("Agendamento").first.click(timeout=5_000)
                    await page.wait_for_timeout(2000)
                except Exception as e:
                    log.warning("   CMS: navegação pelo menu falhou — %s", e)

            log.info("   CMS: URL do formulário: %s", page.url)
            await _cms_screenshot(page, "cms_form.png")

            # ── Diagnóstico dos elementos do formulário ─────────────────────────
            form_info = await page.evaluate("""() => ({
                selects: Array.from(document.querySelectorAll('select')).map((el, i) => ({
                    i, options: Array.from(el.options).map(o => o.text)
                })),
                inputs: Array.from(document.querySelectorAll('input')).map((el, i) => ({
                    i, type: el.type, placeholder: el.placeholder,
                    name: el.name, id: el.id
                })),
                textareas: Array.from(document.querySelectorAll('textarea')).map((el, i) => ({
                    i, placeholder: el.placeholder, name: el.name, id: el.id
                }))
            })""")
            log.info("   CMS selects  : %s", form_info.get("selects",   []))
            log.info("   CMS inputs   : %s", form_info.get("inputs",    []))
            log.info("   CMS textareas: %s", form_info.get("textareas", []))

            # ── Dropdowns ──────────────────────────────────────────────────────
            await _cms_selecionar_dropdown(page, "Parceiro",         "Nova Era")
            await _cms_selecionar_dropdown(page, "Rede",             rede_cms)
            await _cms_selecionar_dropdown(page, "Tipo de mensagem", "Dica Zeuss")
            await _cms_selecionar_dropdown(page, "Tipo de operação", "Msg Avulsa")
            await _cms_selecionar_dropdown(page, "Tipo de envio",    "push")

            # ── Data ── id="date", máscara "dd/mm/aaaa" ───────────────────────
            # Campo com máscara — fill() não dispara os eventos da máscara.
            # Usar click + press_sequentially com apenas os dígitos (sem barras);
            # a máscara insere "/" automaticamente ao detectar cada dígito.
            # Formato: "29/05/2026" → digitar "29052026"
            log.info("   CMS: preenchendo data '%s'...", data_br)
            data_digits = data_br.replace("/", "")   # "29052026"
            await page.locator("#date").click()
            await page.locator("#date").press_sequentially(data_digits, delay=50)

            # ── Hora ── id="hour", máscara "--:--" ─────────────────────────────
            # Mesmo princípio: digitar apenas dígitos "1700" → máscara gera "17:00"
            log.info("   CMS: preenchendo hora '%s'...", hora)
            hora_digits = hora.replace(":", "")      # "1700"
            await page.locator("#hour").click()
            await page.locator("#hour").press_sequentially(hora_digits, delay=50)

            # ── Mensagem ── id="message", name="message" ────────────────────────
            log.info("   CMS: preenchendo mensagem...")
            await page.fill("#message", mensagem, timeout=5000)
            log.info("   CMS: mensagem preenchida.")

            # ── Importar base (file upload) ────────────────────────────────────
            tamanho_mb = csv_path.stat().st_size / 1_048_576
            log.info("   CMS: importando base '%s' (%.1f MB)...", csv_path.name, tamanho_mb)
            if tamanho_mb > 0.8:
                log.warning(
                    "   ⚠️  Base grande (%.1f MB) — o CMS pode demorar ou travar com "
                    "Out of Memory. Se falhar, esta campanha precisa ser agendada manualmente.",
                    tamanho_mb
                )
            try:
                async with page.expect_file_chooser(timeout=8000) as fc_info:
                    await page.click('button:has-text("Importar base")', timeout=5000)
                fc = await fc_info.value
                await fc.set_files(str(csv_path))
                log.info("   CMS: arquivo enviado.")

                # Aguardar confirmação do upload — bases grandes (>500KB) levam
                # mais de 5s. Esperar o toast "Base carregada" aparecer (até 90s)
                # e depois sumir antes de clicar em Salvar.
                try:
                    log.info("   CMS: aguardando confirmação do upload...")
                    await page.wait_for_selector(
                        "text=/Base carregada|Sucesso/i",
                        state="visible", timeout=90_000
                    )
                    log.info("   CMS: upload confirmado pelo CMS.")
                    await page.wait_for_selector(
                        "text=/Base carregada|Sucesso/i",
                        state="hidden", timeout=20_000
                    )
                except Exception:
                    # Toast não detectado — verificar se a página ainda está viva
                    try:
                        await page.title()
                    except Exception:
                        log.error(
                            "❌ CMS: aba fechou durante o upload (Out of Memory). "
                            "Base de %.1f MB é grande demais para o CMS — agendar manualmente.",
                            tamanho_mb
                        )
                        return False
                    log.warning("   CMS: toast de upload não detectado — aguardando 15s.")
                    await page.wait_for_timeout(15_000)

            except Exception as e:
                log.error("❌ CMS: falha ao importar base — %s", e)
                await _cms_screenshot(page, "cms_erro_upload.png")
                return False

            # ── Espera proporcional ao tamanho antes de Salvar ───────────────
            # O CMS processa a base internamente após o toast — bases grandes
            # precisam de mais tempo antes de aceitar o Salvar sem travar.
            # Escala: 0 s para < 0,3 MB | +5 s por 100 KB acima de 0,3 MB | máx 60 s
            if tamanho_mb > 0.3:
                espera_extra_s = min(60, int((tamanho_mb - 0.3) * 50))
                log.info(
                    "   CMS: base grande (%.1f MB) — aguardando %ds antes de Salvar...",
                    tamanho_mb, espera_extra_s
                )
                await page.wait_for_timeout(espera_extra_s * 1_000)

            # ── Verificar se a página ainda está viva antes de Salvar ─────────
            try:
                await page.title()
            except Exception:
                log.error(
                    "❌ CMS: aba fechou após upload (Out of Memory). "
                    "Base de %.1f MB é grande demais para o CMS — agendar manualmente.",
                    tamanho_mb
                )
                return False

            # ── Salvar ────────────────────────────────────────────────────────
            log.info("   CMS: clicando em Salvar...")

            # dispatch_event contorna overlays de animação do Chakra UI
            btn_salvar = page.locator('button[type="submit"]:has-text("Salvar")')
            try:
                await btn_salvar.dispatch_event("click", timeout=5000)
            except Exception as e_click:
                # Verificar se a página fechou antes de tentar fallback
                _pagina_morta = any(
                    x in str(e_click).lower()
                    for x in ("closed", "context", "target page")
                )
                if _pagina_morta:
                    log.error(
                        "❌ CMS: aba fechou ao tentar Salvar (Out of Memory). "
                        "Base de %.1f MB é grande demais para o CMS — agendar manualmente.",
                        tamanho_mb
                    )
                    return False
                try:
                    await page.evaluate(
                        "document.querySelector('button[type=\"submit\"]').click()"
                    )
                except Exception as e_eval:
                    if any(x in str(e_eval).lower() for x in ("closed", "context", "target page")):
                        log.error(
                            "❌ CMS: aba fechou ao tentar Salvar (Out of Memory). "
                            "Base de %.1f MB é grande demais para o CMS — agendar manualmente.",
                            tamanho_mb
                        )
                    else:
                        log.error("❌ CMS: falha ao clicar em Salvar — %s", e_eval)
                    return False

            # Aguardar redirecionamento após Salvar (até 30s para bases grandes)
            try:
                await page.wait_for_url(
                    lambda url: "/messages/schedule" not in url,
                    timeout=30_000
                )
                log.info("✅ CMS: agendamento confirmado — redirecionado para: %s", page.url)
                return True
            except Exception:
                pass

            url_pos = page.url
            log.info("   CMS: URL pós-Salvar: %s", url_pos)

            if "/messages/schedule" not in url_pos:
                log.info("✅ CMS: agendamento confirmado — página redirecionada para: %s", url_pos)
                return True

            # Ainda no formulário — verificar erros de validação
            erros = await page.locator("text=/inválid|obrigatóri|erro/i").count()
            if erros > 0:
                log.error("❌ CMS: formulário com erros de validação.")
                await _cms_screenshot(page, "cms_pos_salvar.png")
                return False

            # O CMS NÃO redireciona ao agendar: em vez disso, RESETA o formulário
            # (dropdowns → 'Selecione', Data/Hora/Mensagem vazios). Esse reset é o
            # sinal confiável de sucesso. Confirmamos que os campos foram limpos.
            try:
                estado = await page.evaluate("""() => ({
                    data: (document.querySelector('#date')?.value || '').trim(),
                    hora: (document.querySelector('#hour')?.value || '').trim(),
                    msg:  (document.querySelector('#message')?.value || '').trim(),
                })""")
            except Exception:
                estado = {"data": "", "hora": "", "msg": ""}

            if not estado["data"] and not estado["hora"] and not estado["msg"]:
                log.info("✅ CMS: agendamento confirmado — formulário resetado após Salvar.")
                await _cms_screenshot(page, "cms_pos_salvar.png")
                return True

            # Formulário AINDA preenchido e sem redirect: aí sim é ambíguo → não
            # marca ENVIADO, pede conferência manual.
            log.error("❌ CMS: Salvar sem confirmação (form não resetou, sem redirect) — "
                      "confira manualmente no CMS antes de reprocessar. Estado: %s", estado)
            await _cms_screenshot(page, "cms_pos_salvar_ambiguo.png")
            return False

        except Exception as e:
            log.error("❌ CMS: erro durante agendamento — %s", e)
            await _cms_screenshot(page, "cms_erro.png")
            return False

        finally:
            await page.close()           # fecha só a aba criada pelo TALOS
            if not via_cdp:
                await browser.close()    # fecha o Chrome apenas se foi o TALOS que abriu


# ═══════════════════════════════════════════════════════════════════════════════
#  AGENDAMENTO SMS — eMercado / Gestor de Campanhas
# ═══════════════════════════════════════════════════════════════════════════════

# Nomes de mês como o bootstrap-datepicker do eMercado exibe (pt-BR)
_GC_MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
             "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]

# Pausa visível entre cada passo/ação do fluxo SMS (ms) — para acompanhar a olho
_GC_DELAY = 2000


async def _gc_click_texto(page, texto: str, css: str = None, timeout: int = 8000) -> bool:
    """
    Clica no primeiro elemento VISÍVEL cujo texto/valor seja exatamente `texto`.
    Robusto a tag (button/a/input/div). Se `css` for dado, restringe o escopo.
    Usa clique via JS (dispara o handler jQuery/bootstrap do eMercado).
    """
    js = """([txt, css]) => {
        const base = css ? Array.from(document.querySelectorAll(css))
                         : Array.from(document.querySelectorAll('button,a,input[type=button],input[type=submit],span,div'));
        const vis = e => e.offsetParent !== null && !e.disabled;
        const val = e => (e.innerText || e.value || '').trim();
        let cand = base.filter(e => vis(e) && val(e) === txt);
        if (!cand.length) cand = base.filter(e => vis(e) && val(e).startsWith(txt));
        if (cand.length) { cand[0].click(); return true; }
        return false;
    }"""
    passos = max(1, int(timeout / 500))
    for _ in range(passos):
        if await page.evaluate(js, [texto, css]):
            return True
        await page.wait_for_timeout(500)
    return False


async def _gc_proximo(page) -> bool:
    """Clica no botão 'Próximo' visível da etapa atual."""
    return await _gc_click_texto(page, "Próximo", timeout=8000)


async def _gc_set_date(page, input_id: str, dt) -> bool:
    """Define uma data no datepicker (bootstrap-datepicker), navegando o mês e clicando no dia."""
    import re
    await page.locator(f"#{input_id}").click()
    dp = page.locator(".datepicker.datepicker-dropdown:visible").last
    try:
        await dp.wait_for(state="visible", timeout=5000)
    except Exception:
        log.warning("   SMS: datepicker de #%s não abriu.", input_id)
        return False
    # O dropdown contém 3 views (dias/meses/anos) e CADA uma tem .datepicker-switch,
    # th.next e th.prev — isso quebra o modo estrito do Playwright (resolve p/ 3 elementos).
    # Escopamos tudo à view de DIAS (padrão ao abrir), onde os elementos são únicos.
    dias = dp.locator(".datepicker-days")
    alvo = (dt.year, dt.month)
    for _ in range(48):
        sw = (await dias.locator(".datepicker-switch").first.inner_text()).strip()
        partes = sw.split()
        if len(partes) == 2 and partes[0] in _GC_MESES:
            cur = (int(partes[1]), _GC_MESES.index(partes[0]) + 1)
            if cur == alvo:
                break
            await dias.locator("th.next" if cur < alvo else "th.prev").first.click()
            await page.wait_for_timeout(150)
        else:
            break
    await dias.locator("td.day:not(.old):not(.new)",
                       has_text=re.compile(rf"^{dt.day}$")).first.click()
    await page.wait_for_timeout(300)
    return True


async def _gc_set_time(page, input_id: str, hh: int, mm: int) -> bool:
    """Define hora no clockpicker: clica na hora e depois no minuto (ticks por texto)."""
    import re
    await page.locator(f"#{input_id}").click()
    pop = page.locator(".clockpicker-popover:visible")
    try:
        await pop.wait_for(state="visible", timeout=5000)
    except Exception:
        log.warning("   SMS: clockpicker de #%s não abriu.", input_id)
        return False
    hora_txt = "00" if hh == 0 else str(hh)   # 1–12 sem zero; 13–23 e 00 como exibidos
    await pop.locator(".clockpicker-hours .clockpicker-tick",
                      has_text=re.compile(rf"^{hora_txt}$")).first.click()
    await page.wait_for_timeout(400)
    min_txt = f"{mm:02d}"
    await pop.locator(".clockpicker-minutes .clockpicker-tick",
                      has_text=re.compile(rf"^{min_txt}$")).first.click()
    await page.wait_for_timeout(400)
    return True


async def _gc_marcar_audiencia(page, chave: str) -> bool:
    """Marca o checkbox da linha de audiência cujo texto contém `chave` (ex.: o ID Monday)."""
    return await page.evaluate("""(chave) => {
        const rows = Array.from(document.querySelectorAll('tr'));
        for (const r of rows) {
            if ((r.innerText || '').includes(chave)) {
                const cb = r.querySelector('input[type=checkbox]');
                if (cb) { if (!cb.checked) cb.click(); return true; }
            }
        }
        return false;
    }""", chave)


async def sms_agendar_campanha(campanha: dict, csv_path: "Path", finalizar: bool = False) -> bool:
    """
    Agenda (ou prepara até a Revisão) uma campanha de SMS no Gestor de Campanhas
    (eMercado), via Playwright, reaproveitando a sessão do Chrome de debug (9222).

    finalizar=False  → percorre todas as etapas e PARA na Revisão (não clica em
                       'Criar Campanha'). Serve para conferência.
    finalizar=True   → conclui clicando em 'Criar Campanha'.
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.error("❌ Playwright não instalado.")
        return False

    item_id    = campanha["id"]
    # A coluna REFERÊNCIA do Monday é uma FÓRMULA — o texto vem vazio pela API.
    # Então reconstruímos a referência (idêntica à fórmula) com montar_referencia,
    # sem sanitizar (preserva ':' etc., como no Monday). NUNCA usar o nome do item.
    referencia = (campanha.get("referencia") or montar_referencia(campanha, sanitizar=False)).strip()
    # Nome enviado ao eMercado: ASCII seguro (sem — · ª acentos), senão a audiência
    # não é criada. Mantém o ID Monday no fim, que é como casamos a linha da audiência.
    referencia_em = _ascii_seguro(referencia)
    data       = campanha.get("data", "").strip()
    hora       = campanha.get("hora", "").strip()
    mensagem   = campanha.get("mensagem", "").strip()

    # Data Monday "YYYY-MM-DD" → datetime
    try:
        dt_obj = datetime.strptime(data, "%Y-%m-%d")
    except ValueError:
        log.error("❌ SMS: data inválida '%s' (esperado YYYY-MM-DD).", data)
        return False

    # Hora Monday "HH:MM" ou "I:MM AM/PM" → (hh, mm) 24h
    hh = mm = None
    for fmt in ("%H:%M", "%I:%M %p"):
        try:
            t = datetime.strptime(hora, fmt)
            hh, mm = t.hour, t.minute
            break
        except ValueError:
            continue
    if hh is None:
        log.error("❌ SMS: hora inválida '%s'.", hora)
        return False

    # Nome do arquivo enviado ao eMercado: ASCII seguro também (o nome original
    # tem — · ª acentos). O conteúdo é o mesmo; só o nome do upload muda.
    nome_arquivo_em = f"base_{item_id}.csv"

    log.info("📲 SMS: iniciando agendamento (eMercado)...")
    log.info("   Nome (eMercado): %s", referencia_em)
    log.info("   Data: %s | Hora início: %02d:%02d | Hora fim: 22:00", dt_obj.strftime("%d/%m/%Y"), hh, mm)
    log.info("   Mensagem: %s...", mensagem[:60])
    log.info("   Base: %s (enviada como %s)", csv_path.name, nome_arquivo_em)

    # Comprovante do que será inserido no eMercado — guardado na própria campanha
    # (lido pelo app para o Histórico detalhado). Reflete o que de fato é enviado.
    vol_base = _contar_linhas_csv(csv_path, fallback=campanha.get("volume", ""))
    campanha["_envio"] = {
        "canal":       "SMS",
        "nome":        referencia_em,
        "data":        dt_obj.strftime("%d/%m/%Y"),
        "hora_inicio": f"{hh:02d}:{mm:02d}",
        "data_fim":    dt_obj.strftime("%d/%m/%Y"),
        "hora_fim":    "22:00",
        "provedor":    "SMS Marketing Short",
        "audiencia":   referencia_em,
        "base":        nome_arquivo_em,
        "volume":      vol_base,
        "mensagem":    mensagem,
    }

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=30_000)
        except Exception as e:
            log.error("❌ SMS: Chrome de debug (9222) não encontrado: %s", e)
            return False
        ctx  = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await ctx.new_page()
        page.set_default_timeout(20_000)
        _manter_aba = False   # se True, deixa a aba aberta (modo conferência)

        try:
            # ── Sessão / login ───────────────────────────────────────────────
            await page.goto(f"{GC_URL}/Home", wait_until="domcontentloaded", timeout=40_000)
            await page.wait_for_timeout(1000)
            if "Login" in page.url:
                log.error("❌ SMS: eMercado SEM sessão ativa. Faça login em %s no Chrome de debug "
                          "(o login automático é bloqueado pela plataforma) e rode de novo.", GC_URL)
                return False
            log.info("   SMS: sessão eMercado ativa.")

            # ── Abrir formulário de criação ──────────────────────────────────
            await page.goto(f"{GC_URL}/Campaign/Create", wait_until="domcontentloaded", timeout=40_000)
            await page.wait_for_timeout(_GC_DELAY)

            # ── PASSO 1 — Dados ──────────────────────────────────────────────
            log.info("   SMS [1/5]: Dados...")
            await page.fill("#nameCampaign", referencia_em)
            await page.wait_for_timeout(_GC_DELAY)
            ok_d1 = await _gc_set_date(page, "dateStartInput", dt_obj)
            await page.wait_for_timeout(_GC_DELAY)
            ok_t1 = await _gc_set_time(page, "timeStartInput", hh, mm)
            await page.wait_for_timeout(_GC_DELAY)
            ok_d2 = await _gc_set_date(page, "dateEndInput", dt_obj)
            await page.wait_for_timeout(_GC_DELAY)
            ok_t2 = await _gc_set_time(page, "timeEndInput", 22, 0)   # Hora fim sempre 22:00
            await page.wait_for_timeout(_GC_DELAY)
            if not (ok_d1 and ok_t1 and ok_d2 and ok_t2):
                log.error("❌ SMS: date/clockpicker não abriu — abortando para não agendar com data/hora default.")
                await _cms_screenshot(page, "sms_1_dados_falha.png")
                return False
            # Conferência dos valores que ficaram nos campos — VALIDADA (não só logada)
            vals = await page.evaluate("""() => ({
                nome: document.querySelector('#nameCampaign')?.value,
                dini: document.querySelector('#dateStartInput')?.value,
                tini: document.querySelector('#timeStartInput')?.value,
                dfim: document.querySelector('#dateEndInput')?.value,
                tfim: document.querySelector('#timeEndInput')?.value,
            })""")
            log.info("   SMS: campos → %s", vals)
            esperado = {"dini": dt_obj.strftime("%d/%m/%Y"), "tini": f"{hh:02d}:{mm:02d}",
                        "dfim": dt_obj.strftime("%d/%m/%Y"), "tfim": "22:00"}
            divergentes = {k: (vals.get(k), v) for k, v in esperado.items() if vals.get(k) != v}
            if divergentes:
                log.error("❌ SMS: campos divergem do esperado %s — abortando.", divergentes)
                await _cms_screenshot(page, "sms_1_dados_falha.png")
                return False
            await _cms_screenshot(page, "sms_1_dados.png")
            await _gc_proximo(page)
            await page.wait_for_timeout(_GC_DELAY)

            # ── PASSO 2 — Canal ──────────────────────────────────────────────
            log.info("   SMS [2/5]: Canal SMS...")
            if not await _gc_click_texto(page, "SMS", css="a.btn-outline.btn-block"):
                log.warning("   SMS: card 'SMS' não encontrado.")
            await page.wait_for_timeout(_GC_DELAY)
            # pop-up de provedor → sempre 'SMS Marketing Short'
            if not await _gc_click_texto(page, "SMS Marketing Short", timeout=6000):
                log.warning("   SMS: opção 'SMS Marketing Short' não apareceu (talvez já selecionada).")
            await page.wait_for_timeout(_GC_DELAY)
            await _cms_screenshot(page, "sms_2_canal.png")
            await _gc_proximo(page)
            await page.wait_for_timeout(_GC_DELAY)

            # ── PASSO 3 — Audiência ──────────────────────────────────────────
            log.info("   SMS [3/5]: Audiência (criar + upload)...")
            # Abrir o modal com clique REAL (Bootstrap modal não abre via click JS).
            abriu = False
            for _ in range(3):
                try:
                    await page.locator("a.btn:has-text('Criar Audiência')").first.click(timeout=5000)
                except Exception:
                    pass
                try:
                    await page.locator("#audienceName").wait_for(state="visible", timeout=6000)
                    abriu = True
                    break
                except Exception:
                    await page.wait_for_timeout(1000)
            if not abriu:
                log.error("❌ SMS: o modal 'Criar Audiência' não abriu.")
                await _cms_screenshot(page, "sms_3_modal_falha.png")
                return False
            await page.wait_for_timeout(_GC_DELAY)
            await page.fill("#audienceName", referencia_em)
            await page.wait_for_timeout(_GC_DELAY)
            # Upload com nome de arquivo ASCII seguro (mesmo conteúdo, nome limpo).
            await page.locator("#audienceFile").set_input_files(files=[{
                "name": nome_arquivo_em,
                "mimeType": "text/csv",
                "buffer": csv_path.read_bytes(),
            }])
            log.info("   SMS: base anexada (%s). Criando audiência...", nome_arquivo_em)
            await page.wait_for_timeout(_GC_DELAY)
            # botão 'Criar' do modal (clique real, texto exato)
            try:
                await page.get_by_role("link", name="Criar", exact=True).click(timeout=5000)
            except Exception:
                await _gc_click_texto(page, "Criar", timeout=4000)

            # Aguardar a base ser processada — a cada 10s clica em 'Atualizar Lista'
            # (clique REAL do Playwright — o botão é jQuery e não responde a click JS)
            # e verifica se a audiência já apareceu.
            apareceu = False
            for tentativa in range(1, 13):
                log.info("   SMS: aguardando base na audiência (10s, tentativa %d)...", tentativa)
                await page.wait_for_timeout(10_000)
                try:
                    await page.locator("a.btn:has-text('Atualizar Lista')").first.click(timeout=5000)
                    log.info("   SMS: 'Atualizar Lista' clicado.")
                except Exception:
                    await _gc_click_texto(page, "Atualizar Lista", timeout=4000)
                await page.wait_for_timeout(2500)
                if await _gc_marcar_audiencia(page, str(item_id)):
                    apareceu = True
                    log.info("   SMS: audiência encontrada e selecionada.")
                    break
            if not apareceu:
                log.error("❌ SMS: a base não apareceu na lista de audiências a tempo.")
                await _cms_screenshot(page, "sms_3_audiencia_falha.png")
                return False
            await page.wait_for_timeout(_GC_DELAY)
            await _cms_screenshot(page, "sms_3_audiencia.png")
            await _gc_proximo(page)
            await page.wait_for_timeout(_GC_DELAY)

            # ── PASSO 4 — Mensagem ───────────────────────────────────────────
            log.info("   SMS [4/5]: Mensagem...")
            await page.fill("#message", mensagem)
            await page.wait_for_timeout(_GC_DELAY)
            await _cms_screenshot(page, "sms_4_mensagem.png")
            await _gc_proximo(page)
            await page.wait_for_timeout(_GC_DELAY)

            # ── PASSO 5 — Revisão ────────────────────────────────────────────
            log.info("   SMS [5/5]: Revisão.")
            await page.wait_for_timeout(_GC_DELAY)
            await _cms_screenshot(page, "sms_5_revisao.png")
            if not finalizar:
                log.info("   SMS: ✅ chegou na REVISÃO sem finalizar (finalizar=False). "
                         "Deixei a aba ABERTA no Chrome para você conferir; "
                         "o agendamento NÃO foi concluído.")
                _manter_aba = True
                return True

            # Finaliza: clica em 'Criar Campanha' e aguarda REDIRECT (sucesso) OU
            # a mensagem de erro do eMercado. 'InternalServerError' costuma ser
            # transitório → retenta clicando de novo (a base/audiência já existe;
            # o erro diz que a campanha NÃO foi criada, então re-clicar não duplica).
            ok = False
            ultimo_erro = ""
            for tentativa in range(1, 4):
                log.info("   SMS: finalizando — clicando em 'Criar Campanha' (tentativa %d)...", tentativa)
                try:
                    await page.locator("a.btn:has-text('Criar Campanha')").first.click(timeout=8000)
                except Exception:
                    await _gc_click_texto(page, "Criar Campanha", timeout=6000)

                ultimo_erro = ""
                # aguarda até ~45s: redirect (sucesso) ou mensagem de erro
                for _ in range(22):
                    await page.wait_for_timeout(2000)
                    try:
                        url_atual = page.url
                    except Exception:
                        url_atual = ""
                    if url_atual and "/Campaign/Create" not in url_atual:
                        ok = True
                        break
                    try:
                        ultimo_erro = await page.evaluate(
                            "() => { const m=(document.body.innerText||'')"
                            ".match(/(Erro[^\\n]*|InternalServerError[^\\n]*|Ocorreu algum problema[^\\n]*)/i);"
                            " return m ? m[0].trim().slice(0,180) : ''; }")
                    except Exception:
                        ultimo_erro = ""
                    if ultimo_erro:
                        break
                if ok:
                    break
                if ultimo_erro:
                    log.warning("   ⚠️  eMercado retornou: %s", ultimo_erro)
                    # ANTES de re-clicar, confere na LISTA de campanhas que ela NÃO
                    # foi criada — um 500 pós-criação re-clicado duplicaria o disparo
                    # para milhares de clientes.
                    try:
                        p2 = await ctx.new_page()
                        await p2.goto(f"{GC_URL}/Campaign", wait_until="domcontentloaded",
                                      timeout=30_000)
                        await p2.wait_for_timeout(2500)
                        existe = await p2.evaluate(
                            "(chave)=>((document.body.innerText||'').includes(chave))",
                            str(item_id))
                        await p2.close()
                        if existe:
                            log.warning("   SMS: campanha JÁ consta na lista (erro foi pós-criação) "
                                        "— não vou re-clicar para não duplicar o disparo.")
                            ok = True
                            break
                    except Exception:
                        pass  # lista inacessível — segue o retry (comportamento anterior)
                    if tentativa < 3:
                        log.info("   SMS: retentando em 5s...")
                        await page.wait_for_timeout(5000)
                else:
                    log.warning("   ⚠️  Sem redirect e sem erro visível (timeout).")
                    break

            log.info("   SMS: URL pós-finalizar: %s", page.url)
            await _cms_screenshot(page, "sms_6_criada.png")   # não-fatal
            if ok:
                log.info("   SMS: ✅ campanha agendada (criada) no eMercado.")
            else:
                log.error("   SMS: ❌ não confirmou o agendamento. %s",
                          ("Último erro do eMercado: " + ultimo_erro) if ultimo_erro
                          else "(sem redirect nem mensagem)")
            return ok

        except Exception as e:
            log.error("❌ SMS: erro durante o agendamento — %s", e)
            await _cms_screenshot(page, "sms_erro.png")
            return False
        finally:
            if not _manter_aba:
                try:
                    await page.close()
                except Exception:
                    pass


async def processar_agendamento_sms(campanha: dict, finalizar: bool = False) -> bool:
    """
    Etapa 2 (SMS) — Monday → eMercado. Baixa o CSV do Monday e agenda no
    Gestor de Campanhas. Por padrão NÃO finaliza (para conferência).
    """
    item_id    = campanha["id"]
    referencia = campanha.get("referencia") or campanha.get("nome") or item_id

    for campo in ("mensagem", "data", "hora"):
        if not campanha.get(campo, "").strip():
            log.warning("⚠️  [%s] Campo '%s' vazio no Monday — agendamento SMS ignorado.",
                        referencia, campo)
            return False

    csv_path = monday_baixar_arquivo_campanha(item_id)
    if not csv_path:
        log.error("❌ [%s] Sem CSV disponível — não é possível agendar SMS.", referencia)
        return False

    try:
        ok = await sms_agendar_campanha(campanha, csv_path, finalizar=finalizar)
        if ok and finalizar:
            monday_atualizar_status(item_id, STATUS_ENVIADO)
        return ok
    finally:
        try:
            csv_path.unlink()
            log.info("🗑️  CSV temporário removido: %s", csv_path.name)
        except Exception:
            pass


async def processar_agendamento_cms(campanha: dict) -> bool:
    """
    Etapa 2 do TALOS — Monday → CMS.

    Baixa o CSV já enviado ao Monday e agenda a mensagem de campanha
    no CMS Zeuss. Não requer Qlik nem Chrome com debug port.

    Pré-condições esperadas na campanha Monday:
        Status  : BASE ANALISADA
        Canal   : PUSH
        Arquivos: CSV gerado pela Etapa 1 (Qlik & Monday)
        Data    : Data do disparo preenchida
        Hora    : Hora do disparo preenchida
        Mensagem: Texto da mensagem preenchido
    """
    item_id    = campanha["id"]
    referencia = campanha.get("referencia") or campanha.get("nome") or item_id
    grupo      = campanha.get("grupo", "").upper()
    rede_cms   = CMS_REDE_MAP.get(grupo)

    # ── Validações ────────────────────────────────────────────────────────────
    if not rede_cms:
        log.warning("⚠️  [%s] Grupo '%s' não mapeado em CMS_REDE_MAP — agendamento ignorado.",
                    referencia, grupo)
        return False

    for campo in ("mensagem", "data", "hora"):
        if not campanha.get(campo, "").strip():
            log.warning("⚠️  [%s] Campo '%s' vazio no Monday — agendamento ignorado.",
                        referencia, campo)
            return False

    # ── Baixar CSV do Monday ──────────────────────────────────────────────────
    csv_path = monday_baixar_arquivo_campanha(item_id)
    if not csv_path:
        log.error("❌ [%s] Sem CSV disponível — não é possível agendar.", referencia)
        return False

    try:
        ok = await cms_agendar_mensagem(campanha, csv_path)

        if ok:
            monday_atualizar_status(item_id, STATUS_ENVIADO)

        return ok

    finally:
        # Remover CSV temporário independente do resultado
        try:
            csv_path.unlink()
            log.info("🗑️  CSV temporário removido: %s", csv_path.name)
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
#  PARTE 5 — PROCESSAMENTO PRINCIPAL
# ═══════════════════════════════════════════════════════════════════════════════

async def processar_campanha(campanha: dict, cookies: dict, forcar: bool = False) -> bool:
    _MAX_TENTATIVAS_QLIK = 3
    for _tentativa in range(1, _MAX_TENTATIVAS_QLIK + 1):
        try:
            return await _processar_campanha_impl(campanha, cookies, forcar)
        except (TimeoutError, asyncio.TimeoutError,
                ConnectionError, OSError) as e:
            if _tentativa < _MAX_TENTATIVAS_QLIK:
                espera = 10 * _tentativa
                log.warning(
                    "⚠️  Qlik WebSocket timeout (tentativa %d/%d) — "
                    "reconectando em %ds...",
                    _tentativa, _MAX_TENTATIVAS_QLIK, espera
                )
                await asyncio.sleep(espera)
            else:
                log.error("❌ Qlik WebSocket: %d tentativas esgotadas — %s",
                          _MAX_TENTATIVAS_QLIK, e)
                return False
    return False


async def consultar_volume_cluster(campanha: dict, cookies: dict):
    """
    Consulta SOMENTE o volume do cluster de uma campanha no Qlik.
    Não extrai a base, não salva arquivo, não mexe no Monday.
    Retorna o volume (int) ou None em caso de falha.
    """
    _MAX = 3
    for _tentativa in range(1, _MAX + 1):
        try:
            res = await _processar_campanha_impl(campanha, cookies, forcar=False,
                                                 somente_volume=True)
            return res if isinstance(res, tuple) else None   # (volume, alto_grau_aplicado)
        except (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError) as e:
            if _tentativa < _MAX:
                await asyncio.sleep(10 * _tentativa)
            else:
                log.error("❌ Qlik: %d tentativas esgotadas — %s", _MAX, e)
                return None
    return None


async def _processar_campanha_impl(campanha: dict, cookies: dict, forcar: bool = False,
                                   somente_volume: bool = False):
    cliente = QlikEngineClient(cookies)

    if not await cliente.connect():
        return False
    if not await cliente.abrir_app():
        await cliente.desconectar()
        return False

    await cliente.limpar_selecoes()

    # Interpretar filtros
    filtros = interpretar_cluster(
        campanha["cluster"],
        campanha["grupo"],
        campanha["canal"]
    )
    log.info("🔮 Filtros interpretados: %s", list(filtros.keys()))

    # Regra 8 — base externa: não processar, apenas sinalizar
    if filtros.get("_base_externa"):
        log.warning("⏭️  Campanha '%s' é base externa — processo manual, pulando.",
                    campanha["referencia"] or campanha["id"])
        await cliente.desconectar()
        return False

    # ── Passo 1: bookmark de produto (deve vir ANTES dos demais filtros) ─────────
    bookmark_id = filtros.get("_bookmark_produto")
    if bookmark_id:
        nome_bkm = next((k for k, v in BOOKMARKS_PRODUTO.items() if v == bookmark_id), bookmark_id)
        log.info("    🔖 Aplicando bookmark de produto: %s", nome_bkm)
        ok_bkm = await cliente.aplicar_bookmark(bookmark_id)
        if not ok_bkm:
            log.warning("    ⚠️  Bookmark falhou — prosseguindo sem filtro de produto")

    # ── Passo 2: demais filtros campo a campo ──────────────────────────────────
    for campo, valores in filtros.items():
        if campo.startswith("_"):
            continue  # chaves internas, tratadas separadamente

        if campo == "dias_sem_compra":
            # SEM COMPRAS N DIAS → seleciona valores < N em Qtd Dias Sem Venda Cli Rede
            # usando Select(qMatch="<N") — sintaxe de comparação numérica nativa do Qlik.
            # Depois SelectAlternativa → inverte para quem tem ≥ N dias sem comprar.
            n_dias     = valores
            campo_real = "Qtd Dias Sem Venda Cli Rede"
            log.info("    🗓️  Sem compras %d dias → Select(qMatch='<%d') em '%s'",
                     n_dias, n_dias, campo_real)
            field_r = await cliente._call(
                cliente._app_handle, "GetField", {"qFieldName": campo_real}
            )
            fh = field_r.get("qReturn", {}).get("qHandle")
            if fh:
                sel_r = await cliente._call(fh, "Select", {
                    "qMatch":    f"<{n_dias}",
                    "qSoftLock": False,
                })
                ok = sel_r.get("qReturn", False) or sel_r.get("qSuccess", False)
                if ok:
                    log.info("    ✅ Valores < %d selecionados em '%s'", n_dias, campo_real)
                    await cliente.selecionar_alternativa(campo_real)
                    log.info("    🔄 SelectAlternativa → clientes com ≥ %d dias sem compra", n_dias)
                else:
                    log.warning("    ⚠️  Select(qMatch='<%d') falhou em '%s' | resposta: %s",
                                n_dias, campo_real, sel_r)
            else:
                log.warning("    ⚠️  Campo '%s' não encontrado no modelo", campo_real)

        elif campo.endswith("_alternativa"):
            campo_real = campo.replace("_alternativa", "")
            await cliente.selecionar_valores(campo_real, valores)
            await cliente.selecionar_alternativa(campo_real)

        elif campo == "dias_data_mov":
            # Filtro de período via Data Mov — janela de N dias até hoje.
            # N MESES → N×30 dias | N DIAS → N dias (sem regra de quinzena)
            ok = await cliente.selecionar_por_data_mov(valores)  # valores = int (n_dias)
            if not ok:
                # Os antigos "fallbacks" (filterpane/Ano+Mês) recebiam o int cru onde
                # esperavam lista de meses — sempre falhavam em silêncio e a extração
                # SEGUIA SEM o filtro de período (base inflada). Melhor abortar.
                await cliente.desconectar()
                raise RuntimeError(
                    f"filtro de período ({valores} dias em Data Mov) falhou — "
                    "campanha abortada para não extrair a base sem período")

        else:
            await cliente.selecionar_valores(campo, valores)

    # Wildcard de produto (ex: GRANBON → Produto contendo *GRANBON*)
    # Aceita string (1 padrão) OU lista de strings (OR de múltiplos padrões).
    wildcard_campo = filtros.get("_wildcard_Produto")
    if wildcard_campo:
        if isinstance(wildcard_campo, list):
            await cliente.selecionar_wildcards_or("Produto", wildcard_campo)
        else:
            await cliente.selecionar_wildcard("Produto", wildcard_campo)
        # NÃO COMPRARAM → após selecionar GRANBON, inverte com SelectAlternativa
        if filtros.get("_alternativa_pos_wildcard"):
            await cliente.selecionar_alternativa(filtros["_alternativa_pos_wildcard"])

    # Alto Grau — condicional: só aciona se o volume atual exceder o limite do canal.
    # NOTA: usar `or ""` em vez de default no get() — o Monday pode devolver a chave
    # presente com valor None quando o campo "canal" não foi preenchido na campanha.
    canal = (campanha.get("canal") or "").strip()
    _, vol_max = VOLUME_ALVO.get(canal.upper(), (0, 999_999))
    volume_pre = await cliente.obter_volume_atual()
    if volume_pre is None:
        # Sem leitura confiável de volume, NÃO seguimos: um 0 falso pularia o
        # Alto Grau e extrairia uma base gigante num canal de teto baixo.
        await cliente.desconectar()
        raise RuntimeError("não consegui ler o volume da base — processamento abortado por segurança")

    # Alto Grau — aplicado também na CONSULTA (somente_volume), para refletir o
    # volume real que seria extraído. Aciona quando o volume excede o limite do
    # canal OU quando o cluster pede "ALTO GRAU" explicitamente (_alto_grau_canal —
    # a flag era escrita pela interpretação mas nunca lida; o Grimório já a descrevia).
    alto_grau_explicito = bool(filtros.get("_alto_grau_canal"))
    alto_grau_aplicado = (volume_pre > vol_max) or alto_grau_explicito
    if alto_grau_aplicado:
        if alto_grau_explicito and volume_pre <= vol_max:
            log.info("    📊 Cluster pede ALTO GRAU explícito — acionando (volume %d, limite %d/%s)",
                     volume_pre, vol_max, canal)
        else:
            log.info("    📊 Volume atual %d excede limite %d (%s) — acionando Alto Grau",
                     volume_pre, vol_max, canal)
        await cliente.selecionar_alto_grau(canal)
    else:
        log.info("    📊 Volume atual %d dentro do limite %d (%s) — Alto Grau não necessário",
                 volume_pre, vol_max, canal)

    # Modo "somente volume": devolve o volume JÁ com Alto Grau aplicado (se acionado),
    # sem extrair, sem salvar arquivo e sem mexer no Monday. Limpa e desconecta.
    if somente_volume:
        volume_final = (await cliente.obter_volume_atual()) if alto_grau_aplicado else volume_pre
        if volume_final is None:
            volume_final = volume_pre  # leitura pós-Alto Grau falhou — usa o pré (conservador)
        await cliente.abortar_modal(silencioso=True)
        await cliente.limpar_selecoes()
        await cliente.desconectar()
        log.info("📊 Volume do cluster: %d (limite %s: %d%s)", volume_final, canal or "?",
                 vol_max, " · Alto Grau aplicado" if alto_grau_aplicado else "")
        return (volume_final, alto_grau_aplicado)

    # Extrair dados — usa o ID fixo confirmado (QLIK_OBJ_BASE_ID)
    df = await cliente.obter_dados_tabela()

    # ── Higiene: deixar o app limpo no servidor para próxima sessão ─────────────
    # SelectListObjectValues via filterpane deixa o app em modo modal no servidor
    # (estado persiste por cookie/usuário). Sem essa limpeza, próxima execução
    # quebra com erro 6003 'Modal selection error'. Ver método abortar_modal.
    await cliente.abortar_modal(silencioso=False)
    await cliente.limpar_selecoes()

    await cliente.desconectar()

    if df.empty:
        log.error("❌ Nenhum dado extraído para '%s'", campanha["referencia"])
        return False

    # Campo de telefone confirmado no modelo: "Celular Sem Mascara Cli" (tabela CLIENTE)
    # Tenta localizar a coluna pelo nome; se não achar, cai na primeira coluna
    col_tel = None
    for col in df.columns:
        amostra = df[col].astype(str).str.replace(r"\D", "", regex=True)
        if (amostra.str.len() >= 10).mean() > 0.5:  # maioria parece telefone
            col_tel = col
            break
    if col_tel is None:
        col_tel = df.columns[0]
    telefones = df[col_tel].astype(str).str.replace(r"\D", "", regex=True)
    telefones = telefones[telefones.str.len() >= 10].tolist()

    # Enriquecer com números fixos
    rede_key = campanha["grupo"].upper()
    fixos = NUMEROS_FIXOS.get(rede_key, [])
    todos = list(dict.fromkeys(telefones + fixos))  # dedup preservando ordem

    # Aplicar blacklist — remove números bloqueados de todas as bases
    antes = len(todos)
    todos = [n for n in todos if n not in BLACKLIST]
    removidos = antes - len(todos)
    if removidos:
        log.info("🚫 Blacklist: %d número(s) removido(s)", removidos)

    log.info("📱 Total após enriquecimento: %d números (%d fixos)", len(todos), len(fixos))

    # Nome do arquivo = referência SEM o Base Cluster (a pedido do Pedro — o cluster
    # deixava o nome longo demais e atrapalhava o download).
    # Fórmula: {Data} - {Canal} - {Rede} - {Name} - {ID}. Usamos montar_referencia
    # direto (não a coluna REFERÊNCIA, que é fórmula e viria com o cluster antigo).
    referencia = montar_referencia(campanha)
    # Sanitizar: quebras de linha e espaços múltiplos viram espaço simples;
    # caracteres inválidos no Windows (\/:*?"<>|) são removidos.
    import re as _re
    referencia = _re.sub(r"[\r\n\t]+", " ", referencia)          # newlines → espaço
    referencia = _re.sub(r'[\\/:*?"<>|]', "", referencia)        # chars inválidos no Windows
    referencia = _re.sub(r" {2,}", " ", referencia).strip()      # espaços duplos → simples
    log.info("📛 Referência: %s", referencia)

    # Salvar arquivo
    caminho = PASTA_BASE / f"{referencia}.csv"
    pd.DataFrame({"Celular": todos}).to_csv(caminho, index=False)
    log.info("💾 Arquivo salvo: %s", caminho)

    # Fase 2 — alerta de excesso: quantos celulares desta base JÁ bateram o limite
    # semanal ANTES deste envio (avaliado sobre o log das campanhas anteriores —
    # por isso vem antes de registrar esta própria campanha). Non-fatal.
    try:
        import frequencia_engine as _freq
        alerta = _freq.cruzar_base(todos, limite=_freq.LIMITE_SEMANAL, dias=7)
        campanha["_freq_alerta"] = alerta
        if alerta["n_saturados"] > 0:
            pct = 100.0 * alerta["n_saturados"] / alerta["total"] if alerta["total"] else 0.0
            log.warning("⚠️  Frequência: %d de %d celulares (%.1f%%) já receberam ≥%d "
                       "disparo(s) nos últimos %d dias — risco de saturação nesta campanha.",
                       alerta["n_saturados"], alerta["total"], pct,
                       alerta["limite"], alerta["dias"])
        else:
            log.info("📊 Frequência: nenhum celular desta base está saturado (limite %d/%d dias).",
                     _freq.LIMITE_SEMANAL, 7)
    except Exception as _e:
        log.warning("⚠️  Frequência: não consegui avaliar o alerta de excesso — %s", _e)

    # Fase 1 — log de frequência de disparos por celular (monitoramento de saturação).
    # Non-fatal: se falhar, a extração segue normalmente. Import local (evita circular).
    try:
        import frequencia_engine as _freq
        _freq.registrar_disparo(todos, campanha.get("canal", ""), campanha.get("id", ""),
                                referencia, campanha.get("data", ""), campanha.get("hora", ""))
    except Exception as _e:
        log.warning("⚠️  Frequência: não registrei o log deste disparo — %s", _e)

    # Atualizar Monday: volume + upload do arquivo
    monday_atualizar_volume(campanha["id"], len(todos))
    monday_upload_arquivo(campanha["id"], caminho)

    # Status: só atualiza para BASE ANALISADA no fluxo normal
    # Com --forcar, preserva o status original da campanha
    if forcar:
        log.info("⚡ Modo forçado — status da campanha preservado (sem alteração no Monday)")
    else:
        monday_atualizar_status(campanha["id"])

    # Update rico — resumo do processamento como comentário no item
    texto_update = _montar_update_texto(
        campanha       = campanha,
        filtros        = filtros,
        total_final    = len(todos),
        n_fixos        = len(fixos),
        n_removidos    = removidos,
        alto_grau_aplicado = alto_grau_aplicado,
    )
    monday_criar_update(campanha["id"], texto_update)

    # Apagar arquivo local após todos os uploads
    try:
        caminho.unlink()
        log.info("🗑️  Arquivo local removido: %s", caminho.name)
    except Exception as e:
        log.warning("⚠️  Não foi possível remover o arquivo local: %s", e)

    return True


async def main_async(args):
    if args.dry_run:
        log.info("🔍 Modo dry-run — buscando campanhas no Monday...")
        campanhas = buscar_campanhas_planejadas()
        if campanhas:
            log.info("📋 %d campanha(s) com status PLANEJADO CRM:", len(campanhas))
            for c in campanhas:
                log.info("  [%s] %s | Grupo: %s | Canal: %s | Data: %s",
                         c["id"], c["referencia"], c["grupo"], c["canal"], c["data"])
                log.info("         Cluster: %s", c["cluster"] or "(vazio)")
        else:
            log.warning("⚠️  Nenhuma campanha com status PLANEJADO CRM encontrada.")
            log.warning("   Verifique se o board ID está correto: %s", BOARD_ID)
            log.warning("   E se o token tem permissão de leitura nesse board.")
        return

    # ── Etapa 2: Monday → CMS (não precisa de Qlik nem cookies) ─────────────
    if getattr(args, "agendar", False):
        if not CMS_USER or not CMS_PASSWORD:
            log.error("❌ --agendar requer as variáveis de ambiente CMS_USER e CMS_PASSWORD.")
            sys.exit(1)

        log.info("📅 Modo --agendar: buscando campanhas BASE ANALISADA + PUSH no Monday...")
        campanhas_cms = buscar_campanhas_para_agendar()

        if args.campanha:
            campanhas_cms = [c for c in campanhas_cms if c["id"] == str(args.campanha)]
            if not campanhas_cms:
                log.error("Campanha %s não encontrada com status BASE ANALISADA + canal PUSH.",
                          args.campanha)
                sys.exit(1)

        if not campanhas_cms:
            log.info("ℹ️  Nenhuma campanha pronta para agendamento no CMS.")
            return

        log.info("🚀 Agendando %d campanha(s) no CMS...", len(campanhas_cms))
        for camp in campanhas_cms:
            log.info("\n%s", "═" * 60)
            log.info("📌 Campanha: %s [%s]", camp.get("referencia", camp["id"]), camp["id"])
            ok = await processar_agendamento_cms(camp)
            log.info("   %s", "✅ Agendada" if ok else "❌ Falhou")
        return

    # ── Etapa 1: Qlik & Monday (requer Chrome com debug port) ────────────────
    cookies = await capturar_cookies_do_chrome()
    if not cookies:
        log.error("Sem cookies — abra o Chrome com --remote-debugging-port=9222 e logue no Qlik.")
        sys.exit(1)

    if args.ping:
        cliente = QlikEngineClient(cookies)
        ok = await cliente.connect()
        if ok:
            log.info("🎉 PING OK — Engine API acessível!")
            await cliente.desconectar()
        else:
            log.error("❌ PING FALHOU — Engine API não acessível.")
        return

    if args.campos:
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            await cliente.listar_campos()
            await cliente.desconectar()
        return

    if args.objetos:
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            await cliente.listar_objetos_app()
            await cliente.desconectar()
        return

    if args.dump:
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            await cliente.dump_objetos_completo()
            await cliente.desconectar()
        return

    if getattr(args, "test_date_filter", False):
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            await cliente.testar_filtro_data()
            await cliente.desconectar()
        return

    if getattr(args, "bookmarks", False):
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            await cliente.listar_bookmarks()
            await cliente.desconectar()
        return

    if getattr(args, "churn", False):
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            log.info("🔍 Lendo valores reais do campo 'Churn Cli Rede'...")
            valores = await cliente._debug_campo_valores("Churn Cli Rede", n_linhas=50)
            if valores:
                log.info("  %d valor(es) encontrado(s):", len(valores))
                for v in valores:
                    log.info("    qText: %-35s | qNum: %s", repr(v.get("qText","")), v.get("qNum",""))
            else:
                log.warning("  Campo 'Churn Cli Rede' não retornou valores — verifique o nome do campo.")
            await cliente.desconectar()
        return

    if getattr(args, "grau", False):
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            log.info("🔍 Lendo valores reais do campo 'Grau Fidelidade Cli Rede' (estado limpo)...")
            await cliente.limpar_selecoes()
            valores = await cliente._debug_campo_valores("Grau Fidelidade Cli Rede", n_linhas=50)
            if valores:
                log.info("  %d valor(es) encontrado(s):", len(valores))
                for v in valores:
                    log.info("    qText: %-35s | qNum: %s", repr(v.get("qText","")), v.get("qNum",""))
            else:
                log.warning("  Campo 'Grau Fidelidade Cli Rede' não retornou valores.")
            await cliente.desconectar()
        return

    if getattr(args, "lojas", False):
        cliente = QlikEngineClient(cookies)
        if await cliente.connect() and await cliente.abrir_app():
            await cliente.limpar_selecoes()

            # Filtrar por rede se --rede for informado
            rede_arg = getattr(args, "rede", None)
            if rede_arg:
                rede_qlik = REDE_MAP.get(rede_arg.upper(), "")
                if rede_qlik:
                    log.info("🌐 Aplicando filtro de Rede Preferida: %s", rede_qlik)
                    await cliente.selecionar_valores("Rede Preferida", [rede_qlik])
                else:
                    log.warning("⚠️  Rede '%s' não encontrada no REDE_MAP. Use: %s",
                                rede_arg, list(REDE_MAP.keys()))

            log.info("🏪 Lendo valores do campo 'Loja Preferida'...")
            valores = await cliente._debug_campo_valores("Loja Preferida", n_linhas=500)
            if valores:
                log.info("  %d loja(s) encontrada(s):", len(valores))
                log.info("  %-45s | %s", "qText (nome da loja)", "qNum")
                log.info("  %s", "-" * 60)
                for v in sorted(valores, key=lambda x: x.get("qText", "")):
                    log.info("  %-45s | %s", repr(v.get("qText","")), v.get("qNum",""))
            else:
                log.warning("  Campo 'Loja Preferida' não retornou valores.")
            await cliente.desconectar()
        return

    if getattr(args, "forcar", False):
        # --forcar: busca item pelo ID diretamente, ignora filtro de status
        if not args.campanha:
            log.error("--forcar requer --campanha ID. Exemplo: --campanha 12345 --forcar")
            sys.exit(1)
        log.warning("⚡ Modo forçado — ignorando filtro de status para campanha %s", args.campanha)
        campanha = buscar_campanha_por_id(str(args.campanha))
        if not campanha:
            log.error("Campanha %s não encontrada no Monday.", args.campanha)
            sys.exit(1)
        campanhas = [campanha]
    else:
        campanhas = buscar_campanhas_planejadas()
        if args.campanha:
            campanhas = [c for c in campanhas if c["id"] == str(args.campanha)]
            if not campanhas:
                log.error("Campanha %s não encontrada ou não está PLANEJADO CRM", args.campanha)
                log.error("Use --forcar para processar independente do status.")
                sys.exit(1)

    log.info("🚀 Processando %d campanha(s)...", len(campanhas))
    for camp in campanhas:
        log.info("\n%s", "═" * 60)
        log.info("📌 Campanha: %s [%s]", camp["referencia"], camp["id"])
        ok = await processar_campanha(camp, cookies, forcar=getattr(args, "forcar", False))
        log.info("   %s", "✅ Concluída" if ok else "❌ Falhou")


def main():
    parser = argparse.ArgumentParser(description="Talos — Plano B: Qlik Engine API")
    parser.add_argument("--token",     help="Monday API token (ou use env MONDAY_API_TOKEN)")
    parser.add_argument("--campanha",  help="ID do item Monday a processar (opcional)")
    parser.add_argument("--dry-run",   action="store_true", help="Só lista campanhas, não abre Qlik")
    parser.add_argument("--ping",      action="store_true", help="Testa conectividade com Engine API")
    parser.add_argument("--campos",    action="store_true", help="Lista campos disponíveis no app Qlik")
    parser.add_argument("--objetos",   action="store_true", help="Lista todos os objetos/tabelas de cada sheet")
    parser.add_argument("--dump",      action="store_true", help="Dump COMPLETO: estrutura interna de cada objeto (dimensões, campos, filtros)")
    parser.add_argument("--test-date-filter", action="store_true",
                        help="Diagnóstico: verifica se filtros de data afetam BASE DE NÚMEROS")
    parser.add_argument("--bookmarks",    action="store_true",
                        help="Lista todos os bookmarks do app Qlik com nome e ID")
    parser.add_argument("--churn",        action="store_true",
                        help="Diagnóstico: lista valores reais do campo 'Churn Cli Rede' no Qlik")
    parser.add_argument("--grau",         action="store_true",
                        help="Diagnóstico: lista valores reais do campo 'Grau Fidelidade Cli Rede' no Qlik")
    parser.add_argument("--lojas",        action="store_true",
                        help="Diagnóstico: lista todas as lojas do campo 'Loja Preferida' com qNum (filtre por rede com --rede)")
    parser.add_argument("--rede",         help="Filtra --lojas por rede (ex: 'BOA VISTA', 'MANAUS', 'PORTO VELHO', 'PÁTIO GOURMET')")
    parser.add_argument("--forcar",       action="store_true",
                        help="Força processamento pelo ID mesmo que o status não seja PLANEJADO CRM")
    parser.add_argument("--agendar",      action="store_true",
                        help="Etapa 2: agenda no CMS as campanhas BASE ANALISADA + PUSH (não usa Qlik)")
    args = parser.parse_args()

    if args.token:
        global MONDAY_API_TOKEN
        MONDAY_API_TOKEN = args.token

    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
