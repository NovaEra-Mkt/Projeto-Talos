#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
TALOS — Central de Campanhas (interface gráfica)
=================================================

Aplicativo desktop (Flet) que dá um rosto ao TALOS. NÃO reimplementa nada:
importa o motor `talos_engine_api` e chama as MESMAS funções que o CLI usa.

Telas:
  • Íris        — motor Íris: gera mensagens (IA) e cria itens 'A FAZER' no Monday
  • Central     — fila de campanhas + botões Extrair/Agendar + console ao vivo
  • Grimório    — regras de cluster e marcadores que o TALOS reconhece
  • Marcadores  — CRUD dos bookmarks de produto (bookmarks.json)
  • Conversão   — motor Hipátia: conversão pós-disparo (cruza vendas × listas → Monday)
  • Console     — log completo da sessão (limpar / salvar)
  • Configurações — variáveis de ambiente, pastas, testes de conexão
  • Histórico   — registro das execuções anteriores

Motores: ÍRIS (criação, `iris_engine`), TALOS (extração/agendamento, `talos_engine_api`)
e HIPÁTIA (conversão, `hipatia_engine`). Todos compartilham a camada Monday do TALOS.

Como o motor é assíncrono e usa requests (bloqueante) + Playwright, todo o
trabalho pesado roda numa thread separada (page.run_thread) com seu próprio
event loop asyncio — assim a interface nunca trava.

Uso:
    python talos_app.py            → abre o aplicativo
    python talos_app.py --check    → smoke test (constrói a UI sem abrir janela)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import flet as ft

import talos_engine_api as engine
import hipatia_engine as hipatia
import iris_engine as iris
import setup_wizard as wizard

# ─── Caminhos ────────────────────────────────────────────────────────────────
BASE_DIR      = Path(__file__).parent
HISTORY_FILE  = BASE_DIR / "talos_app_history.json"
GRIMORIO_MD   = BASE_DIR / "memory" / "context" / "cluster-grimorio.md"
# Atalho aberto automaticamente ao abrir o app (Chrome com porta de debug 9222).
# Resolvido via setup_wizard.pasta_desktop() — cobre Desktop redirecionado (OneDrive)
# e funciona em qualquer conta/computador (antes era um caminho fixo do Pedro).
CHROME_ATALHO = str(wizard.caminho_atalho_chrome())
# Ícone do Hermes — fica em assets/ (referenciado pelo nome pelo Flet)
ICON_ASSET = "hermes_icon.png"
ICON_PATH  = Path(__file__).parent / "assets" / ICON_ASSET

# ─── Paleta (tema claro — branco acinzentado + detalhes anil→azul) ─────────────
BG       = "#f4f5f8"   # fundo da página: branco levemente acinzentado
SURFACE  = "#ffffff"   # cartões / superfícies
SURFACE2 = "#eef0f4"   # superfícies secundárias (cartões internos, linhas)
BORDER   = "#d9dde4"   # bordas suaves
TEXT     = "#1f2533"   # texto principal (quase preto azulado)
MUTED    = "#6b7280"   # texto secundário
GREEN    = "#15803d"   # sucesso / "Pronto para agendar"
BLUE     = "#2563eb"   # azul de destaque (links, seleção, info)
AMBER    = "#b45309"   # aviso / "Aguardando base"
RED      = "#dc2626"   # erro / Parar
PURPLE   = "#6d28d9"   # roxo (uso pontual)
TEAL     = "#0e7490"   # volume da base, info auxiliar

# Detalhes em gradiente anil → azul (logo e botões principais)
ANIL     = "#3730a3"   # anil (indigo profundo)
AZUL     = "#2563eb"   # azul
CONSOLE_BG = "#f7f8fa" # console claro, coerente com a paleta

MONO = "Consolas, 'Courier New', monospace"

# Cor de cada nível de log no console
NIVEL_COR = {
    logging.DEBUG:    MUTED,
    logging.INFO:     TEXT,
    logging.WARNING:  AMBER,
    logging.ERROR:    RED,
    logging.CRITICAL: RED,
}


# ─── Handler de logging que joga as mensagens no console da interface ──────────
class UILogHandler(logging.Handler):
    """Captura tudo que o motor escreve em `log` e envia para a UI."""

    def __init__(self, app: "TalosApp"):
        super().__init__()
        self.app = app
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.app.on_log(record.levelno, msg)
        except Exception:
            pass  # nunca deixar o logging derrubar o motor


# ─── Aplicativo ────────────────────────────────────────────────────────────────
class TalosApp:
    def __init__(self, page: ft.Page):
        self.page = page
        self.campaigns: dict[str, dict] = {}   # id -> dict da campanha (lista atual)
        self.selected_ids: set[str] = set()
        self.busy = False
        self.cancelar = False
        self.history: list[dict] = self._load_history()

        # Loop/Task da thread de trabalho — guardados para permitir cancelamento real
        self._worker_loop: asyncio.AbstractEventLoop | None = None
        self._worker_task: asyncio.Task | None = None

        # Referências mutáveis da UI (preenchidas em build)
        self.log_lines: list[tuple[int, str]] = []   # buffer mestre do console
        self.console_sinks: list[ft.ListView] = []    # ListViews de console montados agora
        self._central_cache = None                    # Central é construída uma vez (estado vivo)
        self._mini_console_lv: ft.ListView | None = None
        self._conv_console_lv: ft.ListView | None = None  # console dedicado da Conversão
        self.lista_col: ft.Column | None = None
        self.stat_vals: dict[str, ft.Text] = {}
        self.conn_text: ft.Text | None = None
        self.conn_dot: ft.Container | None = None
        self.action_btn: ft.FilledButton | None = None
        self.btn_buscar: ft.FilledButton | None = None
        self.btn_parar: ft.FilledButton | None = None
        self.progress: ft.ProgressBar | None = None
        self.hist_col: ft.Column | None = None
        self.hist_busca: ft.TextField | None = None
        self._last_ui_update = 0.0   # throttle do page.update() no on_log

        # Conversão (motor Hipátia) — estado da tela
        self.file_picker = None
        self.cv2_primaria: str | None = None
        self.cv2_secundarias: list[str] = []
        self.cv2_ua: str | None = None
        self.cv2_lbl_prim: ft.Text | None = None
        self.cv2_lbl_sec: ft.Column | None = None
        self.cv2_lbl_ua: ft.Text | None = None
        self.cv2_result: ft.Column | None = None
        self.cv2_btn_rodar = None
        self.cv2_data_ini: ft.TextField | None = None
        self.cv2_data_fim: ft.TextField | None = None
        self.cv2_btn_monday = None

        # Íris (motor de criação) — estado da tela
        self.iris = None
        self._iris_body = None
        self._iris_c = {}
        self._iris_slot_c = {}

        # Frequência (monitoramento de saturação — Fase 2)
        self._freq_body = None
        self._freqmod = None

        # Instalação (assistente de configuração p/ computador novo)
        self._wiz_body = None
        self._wiz_c = {}
        self._wiz_console_lv = None
        self._wiz_pendente = False

        self._setup_page()
        self._build()
        self._attach_logging()

    # ── Página ──────────────────────────────────────────────────────────────
    def _setup_page(self):
        self.page.title = "Hermes — Central de Campanhas"
        self.page.theme_mode = ft.ThemeMode.LIGHT
        self.page.bgcolor = BG
        self.page.padding = 0
        try:
            self.page.window.width = 1240
            self.page.window.height = 820
            self.page.window.min_width = 980
            self.page.window.min_height = 640
            self.page.window.maximized = True   # abre em tela cheia (maximizado)
        except Exception:
            pass

    def _attach_logging(self):
        handler = UILogHandler(self)
        handler.setLevel(logging.INFO)
        engine.log.addHandler(handler)
        engine.log.setLevel(logging.INFO)

    # ── Helpers visuais ───────────────────────────────────────────────────────
    def _card(self, content, padding=16, expand=False):
        return ft.Container(
            content=content,
            padding=padding,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            expand=expand,
        )

    def _stat_card(self, chave: str, label: str, cor: str):
        val = ft.Text("—", size=24, weight=ft.FontWeight.W_500, color=cor)
        self.stat_vals[chave] = val
        return ft.Container(
            content=ft.Column([
                ft.Text(label, size=12, color=MUTED),
                val,
            ], spacing=2),
            padding=14, bgcolor=SURFACE2, border_radius=10, expand=True,
        )

    def _badge(self, texto: str, cor: str):
        return ft.Container(
            content=ft.Text(texto, size=11, color=cor),
            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
            bgcolor=ft.Colors.with_opacity(0.14, cor),
            border_radius=999,
        )

    def _grad_btn(self, texto, icone, on_click, tooltip=None):
        """Botão 'detalhe' com gradiente anil → azul (Container clicável)."""
        return ft.Container(
            content=ft.Row([
                ft.Icon(icone, size=18, color="#ffffff"),
                ft.Text(texto, size=14, color="#ffffff", weight=ft.FontWeight.W_500),
            ], spacing=8, tight=True, alignment=ft.MainAxisAlignment.CENTER),
            gradient=ft.LinearGradient(
                begin=ft.Alignment.CENTER_LEFT, end=ft.Alignment.CENTER_RIGHT,
                colors=[ANIL, AZUL],
            ),
            padding=ft.Padding.symmetric(horizontal=16, vertical=11),
            border_radius=8, ink=True, alignment=ft.Alignment.CENTER,
            tooltip=tooltip, on_click=on_click,
        )

    def _logo_control(self):
        """Logo do Hermes: usa a imagem em assets/ se existir; senão, robô em gradiente."""
        if ICON_PATH.exists():
            return ft.Image(src=ICON_ASSET, width=34, height=34, fit=ft.BoxFit.CONTAIN)
        return ft.Container(
            content=ft.Icon(ft.Icons.SMART_TOY_OUTLINED, color="#ffffff", size=20),
            gradient=ft.LinearGradient(
                begin=ft.Alignment.TOP_LEFT, end=ft.Alignment.BOTTOM_RIGHT,
                colors=[ANIL, AZUL]),
            width=34, height=34, border_radius=9, alignment=ft.Alignment.CENTER,
        )

    # ── Construção da UI (barra lateral customizada com grupos) ─────────────────
    # Índices das telas: 0 Central · 1 Grimório · 2 Marcadores · 6 Conversão
    #                    3 Console · 4 Configurações · 5 Histórico
    def _nav_label(self, texto):
        return ft.Container(
            content=ft.Text(texto.upper(), size=11, color=MUTED, weight=ft.FontWeight.W_500),
            padding=ft.Padding.only(left=16, top=14, bottom=2),
        )

    def _nav_item(self, idx, texto, icone, aviso=False):
        # controls[0]=ícone, controls[1]=texto — _navegar() depende dessa ordem
        # para o destaque de seleção; a bolinha de aviso (se houver) vai depois.
        controles = [
            ft.Icon(icone, size=20, color=MUTED),
            ft.Text(texto, size=14, color=TEXT, expand=True),
        ]
        if aviso:
            controles.append(ft.Container(width=8, height=8, border_radius=999,
                                          bgcolor=AMBER, tooltip="Configuração pendente"))
        item = ft.Container(
            content=ft.Row(controles, spacing=12),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            border_radius=8, ink=True,
            on_click=lambda e, i=idx: self._navegar(i),
        )
        self._nav_items[idx] = item
        return item

    def _build(self):
        self._nav_items = {}
        self._nav_sel = 0

        # Serviço de seleção de arquivos (tela Conversão / motor Hipátia).
        self.file_picker = ft.FilePicker()
        try:
            svcs = list(self.page.services or [])
            svcs.append(self.file_picker)
            self.page.services = svcs
        except Exception:
            pass

        # Estado da configuração — decide se mostra aviso no item "Instalação"
        # e para onde a navegação inicial vai (ver final de _build).
        try:
            self._wiz_pendente = not wizard.status_geral()["credenciais_ok"]
        except Exception:
            self._wiz_pendente = False

        sidebar = ft.Container(
            content=ft.Column([
                ft.Container(
                    content=ft.Row([
                        self._logo_control(),
                        ft.Text("HERMES", size=18, weight=ft.FontWeight.W_500, color=ANIL),
                    ], spacing=10),
                    padding=ft.Padding.only(left=14, top=16, bottom=10),
                ),
                self._nav_label("Primeiros passos"),
                self._nav_item(9, "Instalação", ft.Icons.ROCKET_LAUNCH,
                              aviso=self._wiz_pendente),
                ft.Divider(height=14, color=BORDER),
                self._nav_label("Criação"),
                self._nav_item(7, "Íris", ft.Icons.AUTO_AWESOME),
                ft.Divider(height=14, color=BORDER),
                self._nav_label("Segmentação"),
                self._nav_item(0, "Central", ft.Icons.DASHBOARD),
                self._nav_item(1, "Grimório", ft.Icons.MENU_BOOK),
                self._nav_item(2, "Marcadores", ft.Icons.BOOKMARK),
                ft.Divider(height=14, color=BORDER),
                self._nav_label("Conversão"),
                self._nav_item(6, "Conversão", ft.Icons.INSIGHTS),
                ft.Divider(height=14, color=BORDER),
                self._nav_label("Monitoramento"),
                self._nav_item(8, "Frequência", ft.Icons.MONITOR_HEART),
                ft.Divider(height=14, color=BORDER),
                self._nav_label("Sistema"),
                self._nav_item(3, "Console", ft.Icons.TERMINAL),
                self._nav_item(4, "Configurações", ft.Icons.SETTINGS),
                self._nav_item(5, "Histórico", ft.Icons.HISTORY),
            ], spacing=2),
            width=212, bgcolor=SURFACE,
        )

        # Central é construída UMA vez (guarda estado vivo: fila, console, botões).
        # As demais abas são construídas sob demanda ao navegar.
        self._central_cache = self._build_central()
        self.body = ft.Container(content=self._central_cache, expand=True, padding=20)

        self.page.add(ft.Row([sidebar, self.body], expand=True, spacing=0))
        # Computador novo/sem credenciais obrigatórias → abre direto no assistente
        # de instalação em vez da Central (a Central ficaria vazia/sem uso mesmo).
        self._navegar(9 if self._wiz_pendente else 0, inicial=True)

    def _navegar(self, idx, inicial=False):
        if self.busy and not inicial:
            # permitir trocar de aba mesmo ocupado é ok; só não recarrega Central
            pass
        self._nav_sel = idx
        # destaque do item selecionado
        for i, item in (self._nav_items or {}).items():
            sel = (i == idx)
            item.bgcolor = ft.Colors.with_opacity(0.12, AZUL) if sel else None
            row = item.content
            row.controls[0].color = AZUL if sel else MUTED            # ícone
            row.controls[1].color = AZUL if sel else TEXT             # texto
            row.controls[1].weight = ft.FontWeight.W_500 if sel else None

        if idx == 0:
            view = self._central_cache
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        elif idx == 1:
            view = self._build_grimorio()
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        elif idx == 2:
            view = self._build_marcadores()
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        elif idx == 6:
            view = self._build_conversao()   # cria self._conv_console_lv (dedicado)
            self.console_sinks = [s for s in (self._mini_console_lv, self._conv_console_lv)
                                  if s is not None]
        elif idx == 7:
            view = self._build_iris()
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        elif idx == 3:
            view = self._build_console()  # registra o sink da aba Console
        elif idx == 4:
            view = self._build_config()
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        elif idx == 8:
            view = self._build_frequencia()
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        elif idx == 9:
            view = self._build_instalacao()   # cria self._wiz_console_lv (dedicado)
            self.console_sinks = [s for s in (self._mini_console_lv, self._wiz_console_lv)
                                  if s is not None]
        else:
            view = self._build_historico()
            self.console_sinks = [s for s in (self._mini_console_lv,) if s is not None]
        self.body.content = view
        if not inicial:
            self.page.update()

    # ── Tela: Central ─────────────────────────────────────────────────────────
    def _build_central(self):
        # cabeçalho
        self.conn_dot = ft.Container(width=9, height=9, bgcolor=MUTED, border_radius=999)
        self.conn_text = ft.Text("pronto — clique em Buscar Campanhas", size=12, color=MUTED)

        self.btn_buscar = self._grad_btn(
            "Buscar Campanhas", ft.Icons.SEARCH,
            lambda e: self.buscar_campanhas(),
            tooltip="Busca e lista a fila: campanhas PLANEJADO CRM + BASE ANALISADA",
        )
        self.btn_parar = ft.FilledButton(
            content="Parar Extração",
            icon=ft.Icons.STOP_ROUNDED,
            style=ft.ButtonStyle(bgcolor=RED, color="#ffffff"),
            tooltip="Interrompe o processo em andamento",
            disabled=True,
            on_click=lambda e: self.parar_extracao(),
        )

        header = ft.Row([
            ft.Text("Central de campanhas", size=20, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Container(expand=True),
            self.btn_parar,
            ft.Container(
                content=ft.Row([self.conn_dot, self.conn_text], spacing=7),
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                bgcolor=SURFACE2, border_radius=999,
            ),
            ft.IconButton(icon=ft.Icons.REFRESH, icon_color=BLUE, tooltip="Atualizar lista", on_click=lambda e: self.atualizar()),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=10)

        # cartões de estatística
        stats = ft.Row([
            self._stat_card("planejadas", "Planejadas (extrair)", AMBER),
            self._stat_card("analisadas", "Base analisada (agendar)", BLUE),
            self._stat_card("selecionadas", "Selecionadas", GREEN),
            self._stat_card("enviadas", "Enviadas hoje", TEAL),
        ], spacing=12)

        # lista de campanhas
        self.lista_col = ft.Column([], spacing=8, scroll=ft.ScrollMode.AUTO, expand=True)
        lista_box = self._card(
            ft.Column([
                ft.Row([
                    ft.Text("Fila", size=14, weight=ft.FontWeight.W_500, color=TEXT),
                    ft.Container(expand=True),
                    ft.TextButton("Marcar Aguardando Base",
                                  on_click=lambda e: self._marcar_status("PLANEJADO")),
                    ft.TextButton("Marcar Pronto para agendar",
                                  on_click=lambda e: self._marcar_status("BASE ANALISADA")),
                    ft.TextButton("Marcar todas", on_click=lambda e: self._marcar_todas(True)),
                    ft.TextButton("Limpar", on_click=lambda e: self._marcar_todas(False)),
                ]),
                ft.Divider(height=1, color=BORDER),
                self.lista_col,
            ], spacing=10, expand=True),
            expand=True,
        )

        # botão de ação + progresso
        self.action_btn = self._grad_btn(
            "Iniciar Processo", ft.Icons.PLAY_ARROW_ROUNDED,
            lambda e: self.executar(),
            tooltip=("Processa as campanhas selecionadas conforme o status:\n"
                     "• 'Aguardando base' → extrai a base no Qlik\n"
                     "• 'Pronto para agendar' → agenda no CMS\n"
                     "Não agenda uma campanha cuja base foi extraída neste mesmo processo."),
        )
        self.progress = ft.ProgressBar(value=0, color=AZUL, bgcolor=SURFACE2, visible=False)

        # Consultar volume — sem extrair/salvar/Monday. Uma caixa única que detecta
        # se é um CLUSTER (texto) ou um ID de campanha (só dígitos). Bandeira + Canal
        # definem a rede e o limite de volume mostrado no resultado.
        self.cv_entrada = ft.TextField(
            hint_text="Cluster (texto) ou ID da campanha",
            height=40, dense=True, expand=True,
            border_color=BORDER, focused_border_color=BLUE, color=TEXT, text_size=12,
            on_submit=lambda e: self.consultar_volume(),
        )
        self.cv_bandeira = ft.Dropdown(
            label="Bandeira", width=160, dense=True, value="MANAUS",
            options=[ft.dropdown.Option(key=b, text=b) for b in
                     ("MANAUS", "BOA VISTA", "PORTO VELHO", "PÁTIO GOURMET")],
        )
        self.cv_canal = ft.Dropdown(
            label="Canal", width=130, dense=True, value="PUSH",
            options=[ft.dropdown.Option(key=ch, text=ch) for ch in
                     ("PUSH", "SMS", "WTP API")],
        )
        self.volume_result = ft.Text("", size=13, color=TEAL, weight=ft.FontWeight.W_500)
        avulsa = ft.Column([
            ft.Row([ft.Icon(ft.Icons.QUERY_STATS, color=AZUL, size=18),
                    ft.Text("Consultar volume", size=13, weight=ft.FontWeight.W_500, color=TEXT),
                    ft.Container(expand=True), self.volume_result],
                   vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
            ft.Row([self.cv_entrada, self.cv_bandeira, self.cv_canal,
                    ft.OutlinedButton("Consultar", icon=ft.Icons.QUERY_STATS,
                                      on_click=lambda e: self.consultar_volume())],
                   spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Text("Detecta automaticamente: só números = ID de campanha; senão = cluster "
                    "(usa a Bandeira). O limite do Canal é aplicado ao resultado.",
                    size=11, color=MUTED, italic=True),
        ], spacing=8)

        left = ft.Column([
            stats,
            lista_box,
            ft.Row([self.btn_buscar, self.action_btn, ft.Container(expand=True)], spacing=10),
            self.progress,
            ft.Divider(height=1, color=BORDER),
            avulsa,
        ], spacing=14, expand=True)

        # console compacto ao vivo
        mini_console = self._console_box_mini()
        right = ft.Column([
            ft.Row([ft.Icon(ft.Icons.TERMINAL, color=GREEN, size=16),
                    ft.Text("Console ao vivo", size=13, color=MUTED)], spacing=7),
            mini_console,
        ], spacing=10, expand=True)

        return ft.Column([
            header,
            ft.Row([
                ft.Container(left, expand=3),
                ft.Container(right, expand=2),
            ], spacing=16, expand=True),
        ], spacing=16, expand=True)

    # ── Tela: Console ─────────────────────────────────────────────────────────
    def _build_console(self):
        header = ft.Row([
            ft.Text("Console", size=20, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Container(expand=True),
            ft.OutlinedButton("Salvar log", icon=ft.Icons.DOWNLOAD, on_click=lambda e: self._salvar_log()),
            ft.OutlinedButton("Limpar", icon=ft.Icons.DELETE_OUTLINE, on_click=lambda e: self._limpar_console()),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)
        # ListView novo, populado com o histórico acumulado, registrado como sink
        lv = self._novo_console_lv()
        for nivel, msg in self.log_lines[-800:]:
            lv.controls.append(self._console_text(nivel, msg))
        self.console_sinks = [s for s in (self._mini_console_lv, lv) if s is not None]
        full_console = ft.Container(
            content=lv, bgcolor=CONSOLE_BG,
            border=ft.Border.all(1, BORDER), border_radius=10, expand=True,
        )
        return ft.Column([header, full_console], spacing=16, expand=True)

    def _novo_console_lv(self) -> ft.ListView:
        return ft.ListView([], spacing=1, auto_scroll=True, expand=True,
                           padding=ft.Padding.all(12))

    def _console_text(self, nivel: int, msg: str) -> ft.Text:
        return ft.Text(msg, size=12, color=NIVEL_COR.get(nivel, TEXT),
                       font_family=MONO, selectable=True, no_wrap=False)

    def _console_box_mini(self, dedicado: bool = False, attr: str = "_conv_console_lv"):
        """Mini-console. `dedicado=False` = o da Central (criado UMA vez, vive no
        cache, registrado para sempre em console_sinks). `dedicado=True` = cópia
        PRÓPRIA da tela atual, guardada em `self.<attr>` — cada tela usa um `attr`
        diferente (ex.: Conversão='_conv_console_lv', Instalação='_wiz_console_lv')
        para não pisar na referência de outra tela (antes só existia um nome fixo
        e a 2ª tela dedicada sobrescrevia a referência da 1ª, deixando-a órfã)."""
        lv = self._novo_console_lv()
        for nivel, msg in self.log_lines[-200:]:   # backlog: tela nova não nasce vazia
            lv.controls.append(self._console_text(nivel, msg))
        if dedicado:
            setattr(self, attr, lv)
        else:
            self._mini_console_lv = lv
            if lv not in self.console_sinks:
                self.console_sinks.append(lv)
        return ft.Container(
            content=lv, bgcolor=CONSOLE_BG,
            border=ft.Border.all(1, BORDER), border_radius=10, expand=True,
        )

    # ── Tela: Grimório (somente texto) ──────────────────────────────────────────
    def _g_h(self, s):     # título de regra/seção
        return ft.Text(s, size=16, color=BLUE, weight=ft.FontWeight.W_500, selectable=True)

    def _g_sub(self, s):   # subtítulo
        return ft.Text(s, size=13, color=TEXT, weight=ft.FontWeight.W_500, selectable=True)

    def _g_p(self, s):     # parágrafo / nota
        return ft.Text(s, size=13, color=MUTED, no_wrap=False, selectable=True)

    def _g_item(self, gatilho, efeito):
        return ft.Text(f"•  {gatilho}   →   {efeito}", size=13, color=TEXT,
                       no_wrap=False, selectable=True)

    def _build_grimorio(self):
        c = []
        H, S, P, I = self._g_h, self._g_sub, self._g_p, self._g_item
        sep = lambda: ft.Divider(height=10, color=BORDER)

        # Cabeçalho
        c.append(ft.Text("Grimório do Talos", size=20, color=TEXT, weight=ft.FontWeight.W_500))
        c.append(P("Manual completo das regras de interpretação do Base Cluster — "
                   "Monday → Talos → Qlik → Base de Números."))
        c.append(P("Projeto CRM — Nova Era Supermercados · Gestor: Pedro Guedes · "
                   "Fonte: talos_engine_api.py — interpretar_cluster() · "
                   "Atualizado em 16 de junho de 2026."))
        c.append(sep())

        # Introdução
        c.append(H("Introdução"))
        c.append(P("O Talos lê o texto livre do campo Base Cluster no Monday.com e converte cada "
                   "campanha em um conjunto de filtros aplicados no Qlik Sense via Engine API. "
                   "A conversão é feita por 8 regras sequenciais na função interpretar_cluster()."))
        c.append(P("Antes da detecção, o texto é normalizado para MAIÚSCULAS — a busca é sempre "
                   "case-insensitive. As regras operam em ordem de precedência: combinações "
                   "específicas sempre antes de termos isolados, bookmarks antes de filtros diretos."))
        c.append(sep())

        # Regra 1
        c.append(H("Regra 1 — Identificação do cliente"))
        c.append(S("Filtro Cliente Cadastrado:"))
        c.append(I("NÃO CADASTRADOS / NAO CADASTRADOS", '["Não"]'))
        c.append(I("CLIENTES IDENTIFICADOS", '["Sim", "Não"]  (ambos)'))
        c.append(I("(qualquer outro caso — padrão)", '["Sim"]'))
        c.append(P("A ordem importa: NÃO CADASTRADOS é checado primeiro porque é mais específico."))
        c.append(sep())

        # Regra 2
        c.append(H("Regra 2 — Período (janela em Data Mov)"))
        c.append(I("SEM COMPRAS N DIAS / SEM COMPRA N DIAS",
                   "seleciona < N em 'Qtd Dias Sem Venda Cli Rede' e inverte → clientes com ≥ N dias sem comprar"))
        c.append(I("SEM COMPRAS EM <MÊS>", "Mes Ano Mov_alternativa = [<MÊS>] (inverso do mês citado)"))
        c.append(I("N MESES", "dias_data_mov = N × 30 (janela [hoje − N·30, hoje])"))
        c.append(I("N DIAS isolado", "dias_data_mov = N (janela [hoje − N, hoje])"))
        c.append(I("90 DIAS (fallback explícito)", "dias_data_mov = 90"))
        c.append(I("(sem menção a tempo)", "sem filtro de período"))
        c.append(P("Período e inatividade COMBINAM: '3 MESES ... SEM COMPRA 15 DIAS' aplica os "
                   "dois — o período (Data Mov) é aplicado ANTES da inatividade (Qtd Dias Sem Venda)."))
        c.append(sep())

        # Regra 3
        c.append(H("Regra 3 — Rede ou Loja"))
        c.append(P("Ordem de verificação: 1) Grupo de lojas (LOJA_GRUPO_MAP); "
                   "2) Loja individual (LOJA_MAP); 3) Rede Preferida (fallback via campo Rede do Monday)."))
        c.append(S("Grupos de lojas (LOJA_GRUPO_MAP):"))
        c.append(I("LOJAS ATACK", "54 - Max Teixeira, 55 - Dom Pedro, 56 - Coroado, 57 - Torres 2, 58 - Nilton Lins"))
        c.append(I("LOJAS EX-ATACK", "(as mesmas 5 lojas acima)"))
        c.append(S("Lojas individuais (LOJA_MAP — 29 entradas):"))
        for kw, loja in [
            ("FLORES", "10 - Superatacado - Flores"),
            ("GRANDE CIRCULAR", "11 - Superatacado - Grande Circular"),
            ("DJALMA", "12 - Patio Gourmet Djalma"),
            ("VIA NORTE", "13 - Superatacado - Via Norte"),
            ("VIVER MELHOR", "18 - Viver Melhor"),
            ("ADRIANOPOLIS / ADRIANÓPOLIS", "20 - Patio Gourmet Adrianopolis"),
            ("MORADA DO SOL", "22 - Patio Gourmet Morada Sol"),
            ("AV. BRASIL", "26 - Mercantil Nova Era Brasil"),
            ("JATUARANA", "27 - Mercantil Nova Era Jatuar"),
            ("IMIGRANTES", "28 - Mercantil Nova Era Imigra"),
            ("TORRES", "31 - Superatacado - Torres"),
            ("CENTRO", "32 - Superatacado - Centro"),
            ("BARREIRA", "33 - Superatacado - Barreira"),
            ("SILVES", "34 - Superatacado - Silves"),
            ("CIDADE DE DEUS", "35 - Superatacado - Cid. Deus"),
            ("C.PONTE", "36 - Superatacado - C. Ponte"),
            ("JARDIM", "39 - Mercantil Nova Era Ltda"),
            ("CANTUARIA", "41 - Mercantil Nova Era Cantuaria"),
            ("SANTA TEREZA", "43 - Mercantil Nova Era Santa Tereza"),
            ("PONTA NEGRA", "44 - Mercantil Nova Era Ltda"),
            ("ALVORADA", "52 - Superatacado - Alvorada"),
            ("CIDADE NOVA", "53 - Mercantil Nova Era Ltda Cid No"),
            ("MAX TEIXEIRA", "54 - Superatacado Max Teixeira"),
            ("DOM PEDRO", "55 - Superatacado Dom Pedro"),
            ("COROADO", "56 - Superatacado Coroado"),
            ("PARQUE 10", "57 - Superatacado Nova Era Torres 2"),
            ("NILTON LINS", "58 - Superatacado Nova Era Nilton Lins"),
            ("COMPENSA", "7 - Superatacado - Compensa"),
        ]:
            c.append(I(kw, loja))
        c.append(S("Redes (REDE_MAP — via campo do Monday):"))
        for kw, rd in [
            ("MANAUS", "5 - Nova Era Manaus"),
            ("BOA VISTA", "7 - Nova Era Boa Vista"),
            ("PORTO VELHO", "8 - Nova Era Porto Velho"),
            ("PÁTIO GOURMET", "2 - Patio Gourmet"),
        ]:
            c.append(I(kw, rd))
        c.append(sep())

        # Regra 4
        c.append(H("Regra 4 — Produtos"))
        c.append(P("Duas camadas: (1) Bookmarks publicados no Qlik (ApplyBookmark) para combinados "
                   "complexos e categorias especiais; (2) Filtro direto por campo (fallback) quando "
                   "não existe bookmark para o cluster pedido."))
        # 4a/4b GERADOS do bookmarks.json (fonte viva — a lista hardcoded divergia
        # a cada marcador que o Pedro criava/editava na aba Marcadores).
        c.append(S("4a/4b. Marcadores ativos (bookmarks.json, por prioridade):"))
        try:
            regras = sorted(engine.carregar_bookmarks(force=True),
                            key=lambda r: r.get("prioridade", 9999))
        except Exception:
            regras = []
        for r in regras:
            conds = []
            for cond in r.get("condicoes", []):
                conds.append(" + ".join("/".join(grupo) for grupo in cond))
            gatilho = "  —  ou  ".join(conds) or "(sem condições)"
            efeito = r.get("nome", "?")
            if r.get("excluir"):
                efeito += f"  (exceto: {', '.join(r['excluir'])})"
            if not r.get("ativo", True):
                efeito += "  [INATIVO]"
            c.append(I(gatilho, efeito))
        c.append(S("4c. Fallback — filtro direto (sem bookmark publicado):"))
        for g, e in [
            ("ALBUM / ÁLBUM / ALBUNS / ÁLBUNS", "wildcard Produto LIKE *286764* (Copa 2026 — álbum)"),
            ("FIGURINHA / FIGURINHAS", "wildcard Produto LIKE *286765* (Copa 2026 — figurinhas)"),
            ("MERCEARIA (isolado)", 'Nome Departamento = ["MERCEARIA"]'),
            ("AÇOUGUE / ACOUGUE / CARNE (isolado)", 'Nome Departamento = ["ACOUGUE"]'),
            ("LIMPEZA (sem PERFUMARIA)", 'Nome Departamento = ["LIMPEZA"]'),
            ("FRIOS / LATICINIOS / LATICÍNIOS / LATICIONIOS", 'Nome Departamento = ["FRIOS & LATICINIOS"]'),
            ("BEBIDAS (sem ALCOOLICAS explícito)", 'Nome Departamento = ["BEBIDAS"]'),
            ("PEIXARIA / PEIXE / PEIXES", 'Nome Departamento = ["PEIXARIA"]'),
            ("FOOD STATIONS / LANCHONETE / LANCHONETES", 'Nome Departamento = ["FOOD STATIONS"]'),
            ("SORVETE / SORVETES", 'Nome Secao = ["SORVETE"]'),
            ("ENERGÉTICOS / ENERGETICOS / ENERGÉTICO / ENERGETICO", 'Nome Secao = ["ENERG. & ISOTONICOS"]'),
            ("CONVENIÊNCIA / CONVENIENCIA", 'Nome Secao = ["CONVENIENCIA"]'),
        ]:
            c.append(I(g, e))
        c.append(S("4d. GRANBON (wildcard especial):"))
        c.append(I("GRANBON", "Produto LIKE *GRANBON* (via selecionar_wildcard)"))
        c.append(I("NÃO COMPRARAM GRANBON", "aplica wildcard + SelectAlternativa (inverte)"))
        c.append(sep())

        # Regra 5
        c.append(H("Regra 5 — Alto Grau (volume dinâmico)"))
        c.append(P("Cluster contém ALTO GRAU explícito → aciona selecionar_alto_grau. O Alto Grau "
                   "também é acionado automaticamente sempre que o volume pré-extração ultrapassar "
                   "o teto do canal:"))
        # limites lidos do motor (VOLUME_ALVO) — não divergem mais do código
        for _canal, (_alvo, _max) in getattr(engine, "VOLUME_ALVO", {}).items():
            _fmt = f"{_max:,}".replace(",", ".")
            c.append(I(f"Canal {_canal}", f"máx. {_fmt} números"))
        c.append(P("Hierarquia (sobe um grau por vez até bater o teto, depois recua um nível): "
                   "Hera → Poseidon → Hades → Atena → Apollo."))
        c.append(sep())

        # Regra 6
        c.append(H("Regra 6 — Churn (engajamento)"))
        c.append(S("Filtro Churn Cli Rede:"))
        c.append(I("ATIVOS / ATIVO", '["Novo", "Recorrente", "Recuperado"]  (qNums 0, 1, 2)'))
        c.append(I("RISCO DE PERDER / RISCO DE PERDA", '["Risco de Perda", "Alto Risco de Perda"]'))
        c.append(I("RECORRENTES / RECORRENTE", '["Recorrente"]'))
        c.append(I("RECUPERADOS / RECUPERADO", '["Recuperado"]'))
        c.append(I("CLIENTES PERDIDOS / CLIENTES PERDIDAS", '["Perdido"]'))
        c.append(I("CLIENTES NOVOS / NOVO CLIENTE", '["Novo"]'))
        c.append(P("Detalhe técnico: campo selecionado via qIsNumeric=True com qNums hardcoded — "
                   "Novo=0, Recorrente=1, Recuperado=2, Risco=3, Alto Risco=4, Perdido=5."))
        c.append(sep())

        # Regra 7
        c.append(H("Regra 7 — Tipo de compra"))
        c.append(I("ATACADO", 'Tipo Compra = ["Atacado"]'))
        c.append(sep())

        # Regra 8
        c.append(H("Regra 8 — Bases externas (Talos pula)"))
        c.append(P("Quando o cluster contém qualquer destas palavras-chave, o Talos não processa no "
                   "Qlik — sinaliza _base_externa = True e passa para a próxima campanha:"))
        c.append(P("•  CORRIDA BV / CORRIDA BOA VISTA\n"
                   "•  PARTICIPANTES CORRIDA / INSCRITOS CORRIDA\n"
                   "•  PATROCINADORES CORRIDA\n"
                   "•  BASE DESAFIO"))
        c.append(sep())

        # Regra 9
        c.append(H("Regra 9 — Cadastro completo / incompleto"))
        c.append(I("CADASTRO COMPLETO (e CADASTRADO/CADASTRADOS/CADASTROS COMPLETO)",
                   "campo 'Campos Op. Preenc. Cli.' = opção com todos os campos "
                   "(CPF, Data Nasc, Gênero, Est Civil, CEP, End, Nº End, Bairro, Cid, UF)"))
        c.append(I("CADASTRO INCOMPLETO (e CADASTRADOS/CADASTROS INCOMPLETOS)",
                   "seleciona a opção completa e aplica SelectAlternative → fica com "
                   "todas as OUTRAS opções (cadastros incompletos)"))
        c.append(sep())

        # Pós-processamento
        c.append(H("Pós-processamento (sempre aplicado após extração)"))
        c.append(S("Blacklist — 5 telefones removidos de toda base extraída:"))
        c.append(P("92991224184 · 92988381128 · 92992648981 · 92985650349 · 92996090311"))
        c.append(S("Números fixos por rede (adicionados conforme o campo Rede do Monday):"))
        c.append(I("MANAUS", "11 números"))
        c.append(I("BOA VISTA", "10 números"))
        c.append(I("PORTO VELHO", "10 números"))
        c.append(I("PÁTIO GOURMET", "13 números"))
        c.append(sep())

        # Notas finais
        c.append(H("Notas finais"))
        c.append(P("•  Toda detecção opera sobre o texto em MAIÚSCULAS — o cluster pode estar em qualquer caixa."))
        c.append(P("•  Acentos são tratados em ambas as formas (com e sem) na maioria das regras."))
        c.append(P("•  Ordem de precedência importa: combinados antes de individuais; bookmarks antes do fallback."))
        c.append(P("•  Novas regras: editar interpretar_cluster() em talos_engine_api.py."))
        c.append(P("•  Novas lojas: rodar 'python talos_engine_api.py --lojas' e atualizar LOJA_MAP."))
        c.append(P("•  Novos bookmarks: criar/publicar no Qlik e cadastrar na aba MARCADORES do Hermes "
                   "(nome + ID via 'Buscar do Qlik' + palavras/combinações). Sem mexer no código — "
                   "grava no bookmarks.json."))
        c.append(P("— Grimório vivo, em constante evolução — Hipátia, gata negra do mago Pedro"))

        return ft.Column(c, spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)


    # ── Tela: Marcadores (CRUD do bookmarks.json) ───────────────────────────────
    def _mk_cond_to_text(self, condicoes):
        """condicoes → (palavras_txt, combos_txt). Grupo único = palavra; vários = combinação."""
        palavras, combos = [], []
        for cond in condicoes or []:
            if len(cond) == 1:
                palavras.append("/".join(cond[0]))
            else:
                combos.append(" + ".join("/".join(g) for g in cond))
        return "\n".join(palavras), "\n".join(combos)

    def _mk_text_to_cond(self, palavras_txt, combos_txt):
        """(palavras_txt, combos_txt) → condicoes (termos em MAIÚSCULAS; '/' = sinônimos)."""
        conds = []
        for line in (palavras_txt or "").splitlines():
            syns = [s.strip().upper() for s in line.split("/") if s.strip()]
            if syns:
                conds.append([syns])
        for line in (combos_txt or "").splitlines():
            if not line.strip():
                continue
            grupos = []
            for term in line.split("+"):
                syns = [s.strip().upper() for s in term.split("/") if s.strip()]
                if syns:
                    grupos.append(syns)
            if grupos:
                conds.append(grupos)
        return conds

    def _build_marcadores(self):
        self._mk_rules = engine.carregar_bookmarks()
        self._mk_editando = None
        self._mk_qlik_opts = {}

        header = ft.Row([
            ft.Text("Marcadores", size=20, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Container(expand=True),
            ft.Text(f"{len(self._mk_rules)} marcadores", size=12, color=MUTED),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)
        sub = ft.Text("Cadastre marcadores do Qlik e ensine o Hermes a reconhecê-los no cluster "
                      "— sem tocar no código.", size=13, color=MUTED)

        # ── Formulário ──
        self.mk_nome = ft.TextField(label="Nome do marcador", hint_text="TALOS_EXEMPLO",
                                    height=44, dense=True, border_color=BORDER, color=TEXT)
        self.mk_qid = ft.TextField(label="ID do Qlik", hint_text="cole o ID ou use Buscar do Qlik",
                                   height=44, dense=True, border_color=BORDER, color=TEXT,
                                   text_size=12)
        self.mk_qlik_dd = ft.Dropdown(label="Marcadores do Qlik", options=[], dense=True,
                                      expand=True,
                                      on_select=lambda e: self._mk_qlik_escolhido(e.control.value))
        self.mk_palavras = ft.TextField(label="Palavras-chave (uma por linha; / para sinônimos)",
                                        multiline=True, min_lines=2, max_lines=5,
                                        border_color=BORDER, color=TEXT, text_size=12)
        self.mk_combos = ft.TextField(label="Combinações (uma por linha; termos com +; / sinônimos)",
                                      multiline=True, min_lines=2, max_lines=5,
                                      border_color=BORDER, color=TEXT, text_size=12)
        self.mk_prio = ft.TextField(label="Prioridade", width=120, height=44, dense=True,
                                    border_color=BORDER, color=TEXT,
                                    keyboard_type=ft.KeyboardType.NUMBER)
        self.mk_ativo = ft.Switch(label="Ativo", value=True, active_color=GREEN)
        self.mk_form_titulo = ft.Text("Adicionar marcador", size=14,
                                      weight=ft.FontWeight.W_500, color=TEXT)
        self.mk_form_msg = ft.Text("", size=12, color=MUTED)

        form = self._card(ft.Column([
            ft.Row([ft.Icon(ft.Icons.ADD, color=AZUL, size=18), self.mk_form_titulo], spacing=8),
            ft.Row([self.mk_nome, self.mk_qid], spacing=12),
            ft.Row([self.mk_qlik_dd,
                    ft.Container(width=12),   # separação clara entre a caixa e o botão
                    ft.OutlinedButton("Buscar do Qlik", icon=ft.Icons.SEARCH, height=44,
                                      on_click=lambda e: self.buscar_qlik())],
                   spacing=0, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            self.mk_palavras,
            self.mk_combos,
            ft.Text("Dispara se tiver QUALQUER palavra-chave OU TODOS os termos de uma combinação. "
                    "Menor prioridade = verificado primeiro (combinações costumam usar valores baixos).",
                    size=11, color=MUTED, italic=True),
            ft.Row([self.mk_prio, self.mk_ativo, ft.Container(expand=True),
                    ft.TextButton("Limpar", on_click=lambda e: self._mk_novo()),
                    ft.FilledButton("Salvar marcador", icon=ft.Icons.SAVE,
                                    style=ft.ButtonStyle(bgcolor=AZUL, color="#ffffff"),
                                    on_click=lambda e: self._mk_salvar())],
                   spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            self.mk_form_msg,
        ], spacing=10))

        # ── Lista ──
        # altura FIXA (não expand): dentro da coluna externa rolável, expand não
        # ganha viewport e o scroll interno da lista nunca ativava
        self.mk_lista = ft.Column([], spacing=8, scroll=ft.ScrollMode.AUTO, height=380)
        self._mk_render_lista()
        lista_card = self._card(ft.Column([
            ft.Text("Cadastrados", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Divider(height=1, color=BORDER),
            self.mk_lista,
        ], spacing=10, expand=True), expand=True)

        # ── Testador ──
        self.mk_test_input = ft.TextField(hint_text="Cole um texto de cluster para testar…",
                                          height=44, dense=True, border_color=BORDER, color=TEXT,
                                          expand=True, on_submit=lambda e: self._mk_testar())
        self.mk_test_result = ft.Text("", size=13, color=TEXT, no_wrap=False, selectable=True)
        tester = self._card(ft.Column([
            ft.Row([ft.Icon(ft.Icons.SCIENCE, color=AZUL, size=18),
                    ft.Text("Testar interpretação", size=14, weight=ft.FontWeight.W_500, color=TEXT)],
                   spacing=8),
            ft.Row([self.mk_test_input,
                    ft.FilledButton("Testar", on_click=lambda e: self._mk_testar())], spacing=10),
            self.mk_test_result,
            ft.Text("Mostra o marcador/filtros resolvidos na hora — sem rodar extração nem tocar no Qlik.",
                    size=11, color=MUTED, italic=True),
        ], spacing=10))

        return ft.Column([header, sub, form, lista_card, tester],
                         spacing=14, scroll=ft.ScrollMode.AUTO, expand=True)

    def _mk_render_lista(self):
        self.mk_lista.controls.clear()
        for rule in sorted(self._mk_rules, key=lambda r: r.get("prioridade", 9999)):
            nome = rule.get("nome", "")
            palavras_txt, combos_txt = self._mk_cond_to_text(rule.get("condicoes", []))
            chips = []
            for p in [x for x in palavras_txt.split("\n") if x]:
                chips.append(self._badge(p, BLUE))
            for cb in [x for x in combos_txt.split("\n") if x]:
                chips.append(self._badge(cb, GREEN))
            ativo = rule.get("ativo", True)
            self.mk_lista.controls.append(ft.Container(
                content=ft.Row([
                    ft.Column([
                        ft.Text(nome, size=13, weight=ft.FontWeight.W_500, color=TEXT),
                        ft.Row(chips, spacing=6, wrap=True) if chips else
                        ft.Text("(sem gatilhos)", size=11, color=MUTED),
                    ], spacing=4, expand=True),
                    ft.Text(f"#{rule.get('prioridade','?')}", size=11, color=MUTED),
                    ft.Switch(value=ativo, active_color=GREEN, scale=0.8,
                              on_change=lambda e, n=nome: self._mk_toggle(n, e.control.value)),
                    ft.IconButton(ft.Icons.EDIT, icon_color=BLUE, icon_size=18, tooltip="Editar",
                                  on_click=lambda e, n=nome: self._mk_editar(n)),
                    ft.IconButton(ft.Icons.DELETE_OUTLINE, icon_color=RED, icon_size=18, tooltip="Excluir",
                                  on_click=lambda e, n=nome: self._mk_excluir(n)),
                ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.START),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                bgcolor=SURFACE2, border_radius=10,
            ))

    def _mk_novo(self):
        self._mk_editando = None
        self.mk_form_titulo.value = "Adicionar marcador"
        for f in (self.mk_nome, self.mk_qid, self.mk_palavras, self.mk_combos, self.mk_prio):
            f.value = ""
        self.mk_ativo.value = True
        self.mk_form_msg.value = ""
        self.page.update()

    def _mk_editar(self, nome):
        rule = next((r for r in self._mk_rules if r.get("nome") == nome), None)
        if not rule:
            return
        self._mk_editando = nome
        self.mk_form_titulo.value = f"Editando: {nome}"
        self.mk_nome.value = rule.get("nome", "")
        self.mk_qid.value = rule.get("qid", "")
        pal, comb = self._mk_cond_to_text(rule.get("condicoes", []))
        self.mk_palavras.value = pal
        self.mk_combos.value = comb
        self.mk_prio.value = str(rule.get("prioridade", ""))
        self.mk_ativo.value = rule.get("ativo", True)
        self.mk_form_msg.value = ""
        self.page.update()

    def _mk_salvar(self):
        nome = (self.mk_nome.value or "").strip()
        qid = (self.mk_qid.value or "").strip()
        condicoes = self._mk_text_to_cond(self.mk_palavras.value, self.mk_combos.value)
        if not nome:
            self.mk_form_msg.value = "⚠️  Informe o nome do marcador."
            self.mk_form_msg.color = AMBER; self.page.update(); return
        if not qid:
            self.mk_form_msg.value = "⚠️  Informe o ID do Qlik (ou use Buscar do Qlik)."
            self.mk_form_msg.color = AMBER; self.page.update(); return
        if not condicoes:
            self.mk_form_msg.value = "⚠️  Informe ao menos uma palavra-chave ou combinação."
            self.mk_form_msg.color = AMBER; self.page.update(); return

        tem_combo = any(len(cond) > 1 for cond in condicoes)
        try:
            prio = int((self.mk_prio.value or "").strip())
        except ValueError:
            prio = 20 if tem_combo else 38   # padrão: combinações antes dos individuais

        nova = {"nome": nome, "qid": qid, "descricao": "",
                "ativo": bool(self.mk_ativo.value), "prioridade": prio,
                "condicoes": condicoes, "excluir": []}

        # preserva 'excluir' e 'descricao' ao editar
        antiga = next((r for r in self._mk_rules if r.get("nome") == (self._mk_editando or nome)), None)
        if antiga:
            nova["excluir"] = antiga.get("excluir", [])
            nova["descricao"] = antiga.get("descricao", "")
            self._mk_rules[self._mk_rules.index(antiga)] = nova
        else:
            self._mk_rules.append(nova)

        engine.salvar_bookmarks(self._mk_rules)
        engine.log.info("💾 Marcador salvo: %s (prioridade %d).", nome, prio)
        self._mk_rules = engine.carregar_bookmarks(force=True)
        self._mk_render_lista()
        self._mk_novo()
        self.mk_form_msg.value = f"✅ '{nome}' salvo."
        self.mk_form_msg.color = GREEN
        self.page.update()

    def _confirmar(self, titulo, texto, acao, rotulo="Excluir"):
        """Diálogo de confirmação para ações destrutivas (antes: 1 clique apagava)."""
        def _ok(e):
            self.page.pop_dialog()
            acao()
        dlg = ft.AlertDialog(
            title=ft.Text(titulo, size=16, weight=ft.FontWeight.W_500),
            content=ft.Text(texto, size=13),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda e: self.page.pop_dialog()),
                ft.FilledButton(content=rotulo,
                                style=ft.ButtonStyle(bgcolor=RED, color="#ffffff"),
                                on_click=_ok),
            ],
        )
        try:
            self.page.show_dialog(dlg)
        except Exception:
            acao()   # fallback (ex.: smoke test sem janela)

    def _mk_excluir(self, nome):
        self._confirmar("Excluir marcador",
                        f"Excluir o marcador “{nome}” do bookmarks.json? Não tem desfazer.",
                        lambda: self._mk_excluir_exec(nome))

    def _mk_excluir_exec(self, nome):
        self._mk_rules = [r for r in self._mk_rules if r.get("nome") != nome]
        engine.salvar_bookmarks(self._mk_rules)
        engine.log.info("🗑️  Marcador removido: %s", nome)
        self._mk_rules = engine.carregar_bookmarks(force=True)
        self._mk_render_lista()
        self.page.update()

    def _mk_toggle(self, nome, valor):
        rule = next((r for r in self._mk_rules if r.get("nome") == nome), None)
        if rule:
            rule["ativo"] = bool(valor)
            engine.salvar_bookmarks(self._mk_rules)
            engine.log.info("» Marcador %s %s.", nome, "ativado" if valor else "desativado")

    def _mk_qlik_escolhido(self, qid):
        if not qid:
            return
        titulo = self._mk_qlik_opts.get(qid, "")
        self.mk_qid.value = qid
        if titulo and not (self.mk_nome.value or "").strip():
            self.mk_nome.value = titulo
        self.page.update()

    def buscar_qlik(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER)
            return
        self._set_busy(True)
        self.page.run_thread(lambda: self._run_async(self._buscar_qlik_async(), refresh_after=False))

    async def _buscar_qlik_async(self):
        engine.log.info("📚 Buscando marcadores publicados no Qlik...")
        cookies = await engine.capturar_cookies_do_chrome()
        if not cookies:
            engine.log.error("Sem cookies — abra o Chrome (9222) e logue no Qlik.")
            return
        bkms = await engine.listar_bookmarks_qlik(cookies)
        self._mk_qlik_opts = {b["qid"]: b["titulo"] for b in bkms}
        if self.mk_qlik_dd is not None:
            self.mk_qlik_dd.options = [ft.dropdown.Option(key=b["qid"], text=b["titulo"]) for b in bkms]
            self.mk_qlik_dd.label = f"Marcadores do Qlik ({len(bkms)})"
            try:
                self.page.update()
            except Exception:
                pass
        engine.log.info("✅ %d marcador(es) do Qlik carregado(s) no seletor.", len(bkms))

    def _mk_testar(self):
        cluster = (self.mk_test_input.value or "").strip()
        if not cluster:
            return
        try:
            filtros = engine.interpretar_cluster(cluster, "MANAUS", "PUSH")
        except Exception as e:
            self.mk_test_result.value = f"Erro: {e}"
            self.mk_test_result.color = RED
            self.page.update(); return
        qid = filtros.get("_bookmark_produto")
        nome = next((r.get("nome") for r in self._mk_rules if r.get("qid") == qid), None)
        partes = []
        if nome:
            partes.append(f"Marcador → {nome}")
        elif filtros.get("_wildcard_Produto"):
            partes.append(f"Wildcard → {filtros['_wildcard_Produto']}")
        elif filtros.get("Nome Departamento"):
            partes.append(f"Departamento → {', '.join(filtros['Nome Departamento'])}")
        elif filtros.get("Nome Secao"):
            partes.append(f"Seção → {', '.join(filtros['Nome Secao'])}")
        else:
            partes.append("Marcador → (nenhum)")
        if filtros.get("Cliente Cadastrado"):
            partes.append("Cliente → " + ", ".join(filtros["Cliente Cadastrado"]))
        if filtros.get("Churn Cli Rede"):
            partes.append("Churn → " + ", ".join(filtros["Churn Cli Rede"]))
        if filtros.get("dias_data_mov"):
            partes.append(f"Período → {filtros['dias_data_mov']} dias")
        self.mk_test_result.value = "   •   ".join(partes)
        self.mk_test_result.color = TEXT
        self.page.update()

    # ── Tela: Conversão (motor Hipátia) ─────────────────────────────────────────
    def _build_conversao(self):
        header = ft.Row([
            ft.Icon(ft.Icons.INSIGHTS, color=ANIL, size=22),
            ft.Text("Conversão", size=20, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Container(
                content=ft.Text("motor Hipátia", size=11, color=ANIL),
                padding=ft.Padding.symmetric(horizontal=8, vertical=3),
                bgcolor=ft.Colors.with_opacity(0.10, ANIL), border_radius=999,
            ),
            ft.Container(expand=True),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=10)

        intro = ft.Text(
            "Mede a conversão dos disparos do dia anterior. Informe a data: o Hermes "
            "puxa a Base Primária do Qlik e as listas das campanhas do Monday daquela "
            "data, cruza por telefone e grava as métricas — tudo automático.",
            size=12, color=MUTED, no_wrap=False)

        # 1) Base Primária — por padrão vem do QLIK pela data (arquivo é opcional)
        self.cv2_lbl_prim = ft.Text("Qlik (automático pela data)", size=12, color=TEAL, no_wrap=False)
        box_prim = self._card(ft.Column([
            ft.Row([ft.Icon(ft.Icons.TABLE_VIEW, color=BLUE, size=18),
                    ft.Text("1 · Base Primária (vendas)", size=14, weight=ft.FontWeight.W_500, color=TEXT)],
                   spacing=8),
            ft.Text("Por padrão o Hermes extrai a Base Primária do Qlik pela data abaixo "
                    "(seleciona a data, aplica 'Selecionar Celulares' e lê a tabela). "
                    "Se quiser, escolha um arquivo .xlsx/.csv para usar no lugar.",
                    size=11, color=MUTED, no_wrap=False),
            ft.Row([ft.OutlinedButton("Usar arquivo...", icon=ft.Icons.UPLOAD_FILE,
                                      on_click=lambda e: self.page.run_task(self._pick_primaria)),
                    ft.TextButton("Voltar pro Qlik", on_click=lambda e: self._cv2_usar_qlik()),
                    self.cv2_lbl_prim], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=8))

        # 2) Campanhas do Monday — caminho PRINCIPAL (download automático por PERÍODO)
        ontem = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        self.cv2_data_ini = ft.TextField(
            label="Data inicial", value=ontem, width=160, height=46, dense=True,
            hint_text="AAAA-MM-DD", border_color=BORDER, focused_border_color=BLUE,
            color=TEXT, text_size=13)
        self.cv2_data_fim = ft.TextField(
            label="Data final", value=ontem, width=160, height=46, dense=True,
            hint_text="AAAA-MM-DD", border_color=BORDER, focused_border_color=BLUE,
            color=TEXT, text_size=13)
        self.cv2_btn_monday = self._grad_btn(
            "Rodar pelo período (Monday)", ft.Icons.CLOUD_DOWNLOAD,
            lambda e: self.rodar_conversao_monday(),
            tooltip="Para cada dia do período: puxa a base do Qlik e processa as "
                    "campanhas ENVIADO do dia. Datas iguais = um único dia.")
        box_monday = self._card(ft.Column([
            ft.Row([ft.Icon(ft.Icons.CLOUD_DOWNLOAD, color=ANIL, size=18),
                    ft.Text("2 · Campanhas do Monday (PUSH / SMS / WTP API)", size=14,
                            weight=ft.FontWeight.W_500, color=TEXT)], spacing=8),
            ft.Text("Informe o período. Para cada dia, o Hermes puxa a Base Primária do "
                    "Qlik, busca as campanhas ENVIADO daquele dia, baixa a lista anexada "
                    "de cada item e grava as métricas (cada campanha é casada pela sua "
                    "data de disparo). Datas iguais = um único dia. WTP API: anexe o "
                    "RELATÓRIO DE ENTREGA no item (com 'Status da mensagem').",
                    size=11, color=MUTED, no_wrap=False),
            ft.Row([self.cv2_data_ini, ft.Text("até", size=12, color=MUTED),
                    self.cv2_data_fim, self.cv2_btn_monday],
                   spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=8))

        # 3) Arquivos manuais — alternativa OPCIONAL (ex.: WTP API, exceções)
        self.cv2_lbl_sec = ft.Column([ft.Text("nenhuma base selecionada", size=12, color=MUTED)], spacing=2)
        self.cv2_lbl_ua = ft.Text("opcional — nenhum arquivo", size=12, color=MUTED, no_wrap=False)
        self.cv2_btn_rodar = self._grad_btn(
            "Rodar com arquivos", ft.Icons.PLAY_ARROW_ROUNDED,
            lambda e: self.rodar_conversao(),
            tooltip="Processa as bases que você selecionou manualmente e grava no Monday.")
        box_manual = self._card(ft.Column([
            ft.Row([ft.Icon(ft.Icons.FOLDER_OPEN, color=PURPLE, size=18),
                    ft.Text("Alternativa — selecionar arquivos manualmente", size=13,
                            weight=ft.FontWeight.W_500, color=TEXT)], spacing=8),
            ft.Text("Use quando precisar processar arquivos que não estão no Monday "
                    "(ex.: relatório de entrega do WTP API, ou uma exceção pontual). "
                    "A data e o ID do item são lidos do nome de cada arquivo.",
                    size=11, color=MUTED, no_wrap=False),
            ft.Row([ft.OutlinedButton("Bases das campanhas...", icon=ft.Icons.PLAYLIST_ADD,
                                      on_click=lambda e: self.page.run_task(self._pick_secundarias)),
                    ft.OutlinedButton("Base UA PUSH...", icon=ft.Icons.SATELLITE_ALT,
                                      on_click=lambda e: self.page.run_task(self._pick_ua)),
                    ft.TextButton("Limpar", on_click=lambda e: self._cv2_limpar_sec())],
                   spacing=8),
            self.cv2_lbl_sec,
            ft.Row([self.cv2_lbl_ua,
                    ft.TextButton("Remover UA", on_click=lambda e: self._cv2_limpar_ua())],
                   spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Row([self.cv2_btn_rodar, ft.Container(expand=True)]),
        ], spacing=8))

        # Resultados (compartilhado pelos dois fluxos) — altura fixa: expand dentro
        # da coluna externa rolável não ganha viewport (scroll interno não ativava)
        self.cv2_result = ft.Column([], spacing=8, scroll=ft.ScrollMode.AUTO, height=320)
        box_result = self._card(ft.Column([
            ft.Text("Resultado", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Divider(height=1, color=BORDER),
            self.cv2_result,
        ], spacing=10))

        left = ft.Column([
            intro, box_prim, box_monday, box_manual,
            box_result,
        ], spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)

        right = ft.Column([
            ft.Row([ft.Icon(ft.Icons.TERMINAL, color=GREEN, size=16),
                    ft.Text("Console ao vivo", size=13, color=MUTED)], spacing=7),
            self._console_box_mini(dedicado=True),
        ], spacing=10, expand=True)

        # reaplica o estado busy aos botões recém-criados (navegar durante um
        # processo reconstruía a tela com tudo habilitado)
        if self.busy:
            for b in (self.cv2_btn_rodar, self.cv2_btn_monday):
                if b is not None:
                    b.disabled = True
                    b.opacity = 0.45

        return ft.Column([
            header,
            ft.Row([ft.Container(left, expand=3), ft.Container(right, expand=2)],
                   spacing=16, expand=True),
        ], spacing=16, expand=True)

    # ── Conversão: seleção de arquivos (handlers async — rodam no loop da UI) ────
    async def _pick_primaria(self):
        try:
            files = await self.file_picker.pick_files(
                dialog_title="Base Primária (vendas)",
                allowed_extensions=["xlsx", "xls"], allow_multiple=False)
        except Exception as ex:
            engine.log.error("❌ Seleção de arquivo falhou: %s", ex); return
        if files:
            self.cv2_primaria = files[0].path
            self.cv2_lbl_prim.value = "arquivo: " + os.path.basename(self.cv2_primaria)
            self.cv2_lbl_prim.color = TEXT
            self.page.update()

    def _cv2_usar_qlik(self):
        """Descarta o arquivo escolhido e volta a puxar a Base Primária do Qlik."""
        self.cv2_primaria = None
        if self.cv2_lbl_prim:
            self.cv2_lbl_prim.value = "Qlik (automático pela data)"
            self.cv2_lbl_prim.color = TEAL
        self.page.update()

    async def _pick_secundarias(self):
        try:
            files = await self.file_picker.pick_files(
                dialog_title="Bases das campanhas (PUSH/SMS/WTP API)",
                allowed_extensions=["xlsx", "xls", "csv"], allow_multiple=True)
        except Exception as ex:
            engine.log.error("❌ Seleção de arquivos falhou: %s", ex); return
        if files:
            novos = [f.path for f in files if f.path]
            # acumula sem duplicar
            for p in novos:
                if p not in self.cv2_secundarias:
                    self.cv2_secundarias.append(p)
            self._cv2_render_sec()
            self.page.update()

    async def _pick_ua(self):
        try:
            files = await self.file_picker.pick_files(
                dialog_title="Base UA PUSH (opcional)",
                allowed_extensions=["xlsx", "xls"], allow_multiple=False)
        except Exception as ex:
            engine.log.error("❌ Seleção de arquivo falhou: %s", ex); return
        if files:
            self.cv2_ua = files[0].path
            self.cv2_lbl_ua.value = os.path.basename(self.cv2_ua)
            self.cv2_lbl_ua.color = TEXT
            self.page.update()

    def _cv2_render_sec(self):
        self.cv2_lbl_sec.controls.clear()
        if not self.cv2_secundarias:
            self.cv2_lbl_sec.controls.append(
                ft.Text("nenhuma base selecionada", size=12, color=MUTED))
            return
        for p in self.cv2_secundarias:
            nome = os.path.basename(p)
            canal = hipatia.detectar_canal(nome) or "?"
            data = hipatia.extrair_data_arquivo(nome)
            self.cv2_lbl_sec.controls.append(ft.Row([
                ft.Icon(ft.Icons.DESCRIPTION_OUTLINED, size=14, color=MUTED),
                ft.Text(nome, size=12, color=TEXT, no_wrap=False, expand=True),
                self._badge(canal, PURPLE if canal != "?" else RED),
                ft.Text(str(data or "sem data"), size=11,
                        color=MUTED if data else RED),
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER))

    def _cv2_limpar_sec(self):
        self.cv2_secundarias = []
        self._cv2_render_sec()
        self.page.update()

    def _cv2_limpar_ua(self):
        self.cv2_ua = None
        if self.cv2_lbl_ua:
            self.cv2_lbl_ua.value = "opcional — nenhum arquivo"
            self.cv2_lbl_ua.color = MUTED
        self.page.update()

    # ── Conversão: execução (fluxo Monday — download por PERÍODO) ───────────────
    def rodar_conversao_monday(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER); return
        d_ini = (self.cv2_data_ini.value or "").strip()
        d_fim = (self.cv2_data_fim.value or "").strip()
        try:
            di = datetime.strptime(d_ini, "%Y-%m-%d")
            df = datetime.strptime(d_fim, "%Y-%m-%d")
        except ValueError:
            self._snack("Data inválida — use o formato AAAA-MM-DD.", AMBER); return
        if df < di:
            self._snack("A data final é anterior à inicial.", AMBER); return
        n_dias = (df - di).days + 1
        if n_dias > 31:
            self._snack("Período muito longo (máx. 31 dias). Reduza o intervalo.", AMBER); return
        self._set_busy(True)
        self._desabilitar_parar_conversao()
        self.cv2_result.controls.clear()
        origem = "arquivo selecionado" if self.cv2_primaria else "Qlik (Base Primária)"
        periodo = d_ini if d_ini == d_fim else f"{d_ini} a {d_fim} ({n_dias} dias)"
        self.cv2_result.controls.append(
            ft.Text(f"Processando {periodo} — {origem} + Monday...", size=12, color=MUTED))
        self.page.update()
        self.page.run_thread(lambda: self._conversao_monday_worker(d_ini, d_fim))

    def _conversao_monday_worker(self, d_ini, d_fim):
        try:
            base_arquivo = self.cv2_primaria    # None → Hipátia extrai do Qlik por dia
            if base_arquivo:
                engine.log.info("📗 Base Primária: usando o arquivo selecionado (cobre o período).")
            saida = hipatia.rodar_conversao_periodo(d_ini, d_fim, base_arquivo=base_arquivo)
        except engine.MondayBloqueado as e:
            engine.log.error("❌ %s", e)
            self._snack("Monday bloqueado temporariamente — aguarde ~15–30 min e tente de novo.", AMBER)
            saida = None
        except Exception as e:
            engine.log.error("❌ Conversão (período) falhou: %s", e)
            saida = None
        self._set_busy(False)
        self._cv2_mostrar_resultado(saida)
        if saida:
            rotulo = d_ini if d_ini == d_fim else f"{d_ini} a {d_fim}"
            self._record_conversao(rotulo, saida)

    def _record_conversao(self, rotulo, saida):
        """Relatório consolidado da execução da Conversão no Histórico (persistido
        no talos_app_history.json) — permite auditar regressões entre execuções."""
        res = saida.get("resultados", [])
        linhas = []
        for r in res:
            if r.get("erro"):
                linhas.append(f"✗ {r.get('arquivo', '?')}: {r['erro']}")
            else:
                nome = (r.get("nome") or r.get("arquivo") or "?")[:60]
                linhas.append(
                    f"{'✓' if r.get('gravado') else '✗'} {r.get('canal', '?')} · {nome} · "
                    f"{r.get('clientes', 0)} cli · R$ {r.get('faturamento', 0.0):,.2f} · "
                    f"match {r.get('taxa_match', '?')}% ({r.get('tel_lista', '?')} tel)")
        for u in saida.get("ua", []):
            linhas.append(f"UA {u.get('rede','?')} {u.get('data','')} · "
                          f"push {u.get('push','?')} · {u.get('status','')}")
        self.history.append({
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tipo": "conversão", "id": "",
            "referencia": (f"Conversão {rotulo} — {saida.get('gravados', 0)} gravada(s), "
                           f"{saida.get('falhas', 0)} falha(s)"),
            "canal": "", "data": str(rotulo), "hora": "",
            "ok": bool(res) and saida.get("falhas", 0) == 0,
            "detalhes": {
                "data": str(rotulo),
                "campanhas": len(res),
                "gravadas": saida.get("gravados", 0),
                "falhas": saida.get("falhas", 0),
                "resumo": "\n".join(linhas) or "(nenhuma campanha encontrada)",
            },
        })
        del self.history[:-500]
        self._save_history()
        self._refresh_historico()

    # ── Conversão: execução (fluxo manual — arquivos selecionados) ──────────────
    def rodar_conversao(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER); return
        if not self.cv2_primaria:
            self._snack("Selecione a Base Primária de vendas.", AMBER); return
        if not self.cv2_secundarias:
            self._snack("Selecione ao menos uma base de campanha.", AMBER); return
        self._set_busy(True)
        self._desabilitar_parar_conversao()
        self.cv2_result.controls.clear()
        self.cv2_result.controls.append(ft.Text("Processando...", size=12, color=MUTED))
        self.page.update()
        self.page.run_thread(self._conversao_worker)

    def _desabilitar_parar_conversao(self):
        """As conversões (Hipátia) rodam síncronas fora do _run_async — o 'Parar
        Extração' não tem como interrompê-las; desabilitar evita clique inócuo."""
        if self.btn_parar is not None:
            self.btn_parar.disabled = True

    def _conversao_worker(self):
        try:
            saida = hipatia.rodar_conversao(
                self.cv2_primaria, list(self.cv2_secundarias),
                ua_push_path=self.cv2_ua)
        except Exception as e:
            engine.log.error("❌ Conversão falhou: %s", e)
            saida = None
        self._set_busy(False)
        self._cv2_mostrar_resultado(saida)
        if saida:
            self._record_conversao("manual (arquivos)", saida)

    def _cv2_mostrar_resultado(self, saida):
        if self.cv2_result is None:
            return
        self.cv2_result.controls.clear()
        if not saida:
            self.cv2_result.controls.append(
                ft.Text("Não foi possível concluir — confira o console.", size=12, color=RED))
            self.page.update(); return

        for r in saida.get("resultados", []):
            ok = r.get("gravado")
            erro = r.get("erro")
            cor = GREEN if ok else (RED if erro else AMBER)
            icone = ft.Icons.CHECK_CIRCLE if ok else (ft.Icons.ERROR_OUTLINE if erro else ft.Icons.HELP_OUTLINE)
            linhas = [ft.Text(r.get("arquivo", ""), size=12, color=TEXT, no_wrap=False)]
            if erro:
                linhas.append(ft.Text(f"⚠️ {erro}", size=11, color=RED, no_wrap=False))
            else:
                det = (f"{r.get('canal','?')} · {r.get('data_usada','')} · "
                       f"{r.get('clientes',0)} clientes · R$ {r.get('faturamento',0.0):,.2f} · "
                       f"CB R$ {r.get('cashback',0.0):,.2f} · {r.get('atendimentos',0)} atend.")
                if r.get("universo") is not None:
                    det += f" · universo {r['universo']}"
                linhas.append(ft.Text(det, size=11, color=MUTED, no_wrap=False))
                if not ok:
                    linhas.append(ft.Text("item Monday não localizado — não gravado",
                                          size=11, color=AMBER))
            self.cv2_result.controls.append(ft.Container(
                content=ft.Row([
                    ft.Icon(icone, color=cor, size=18),
                    ft.Column(linhas, spacing=2, expand=True),
                ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.START),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                bgcolor=SURFACE2, border_radius=10))

        for u in saida.get("ua", []):
            grav = u.get("status") == "gravado"
            self.cv2_result.controls.append(ft.Container(
                content=ft.Row([
                    ft.Icon(ft.Icons.SATELLITE_ALT, color=TEAL if grav else AMBER, size=16),
                    ft.Text(f"UA PUSH · {u.get('rede','?')} · {u.get('data','')} · "
                            f"push {u.get('push','?')} · {u.get('status','')}",
                            size=11, color=TEXT if grav else AMBER, no_wrap=False, expand=True),
                ], spacing=10),
                padding=ft.Padding.symmetric(horizontal=12, vertical=7),
                bgcolor=SURFACE2, border_radius=10))

        resumo = (f"Concluído — {saida.get('gravados',0)} gravado(s), "
                  f"{saida.get('falhas',0)} falha(s).")
        self.cv2_result.controls.insert(0, ft.Text(resumo, size=13,
                                        weight=ft.FontWeight.W_500, color=TEXT))
        self.page.update()

    # ── Tela: Íris (motor de criação de mensagens) ──────────────────────────────
    def _iris_reset_estado(self):
        self.iris = {
            "step": 1, "origin": None, "bandeira": "MANAUS", "estilo": None,
            "qtd": {"SMS": 1, "PUSH": 1, "WTP": 1},
            "form": {"nome": "", "foco": "", "mecanica": "", "objetivo": "",
                     "produtos": "", "validade": "", "link": "", "extras": ""},
            "evento": {"nome": "", "tipo": "", "mecanica": "", "premio": "",
                       "lojas": "", "validade": "", "link": "", "foco": ""},
            "slots": {"sms": [], "push": [], "wtp": []},
            "encarte_path": None, "encarte": None, "prods_sel": set(),
            "todo": None, "monday": [], "sendlog": [], "busy_msg": "",
            "prompt_gerado": "",
        }
        self._iris_c = {}            # refs de controles do formulário atual
        self._iris_slot_c = {}       # refs dos slots de mensagem (step 3)

    def _build_iris(self):
        if not hasattr(self, "iris") or self.iris is None:
            self._iris_reset_estado()
        header = ft.Row([
            ft.Container(content=ft.Text("✦", size=20, color="#ffffff"),
                         gradient=ft.LinearGradient(begin=ft.Alignment.TOP_LEFT,
                             end=ft.Alignment.BOTTOM_RIGHT, colors=[PURPLE, ANIL]),
                         width=36, height=36, border_radius=10, alignment=ft.Alignment.CENTER),
            ft.Column([
                ft.Text("Íris", size=20, weight=ft.FontWeight.W_500, color=TEXT),
                ft.Text("Gerador de mensagens CRM · cria itens 'A FAZER' no Monday",
                        size=11, color=MUTED),
            ], spacing=0),
            ft.Container(expand=True),
            ft.Container(  # selo de status do motor de IA disponível
                content=ft.Text(
                    ("Claude Code pronto" if iris.tem_claude_code()
                     else ("API pronta" if iris.tem_chave() else "sem motor de IA")),
                    size=11, color=(GREEN if (iris.tem_claude_code() or iris.tem_chave()) else AMBER)),
                padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                bgcolor=SURFACE2, border_radius=999),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=12)

        self._iris_body = ft.Container(expand=True)
        self._iris_render()
        return ft.Column([header, ft.Divider(height=1, color=BORDER), self._iris_body],
                         spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)

    def _iris_stepper(self):
        passos = ["Origem", "Campanha", "Mensagens", "Envio"]
        st = self.iris["step"]
        if st == "prompt":
            st = 2.5   # entre Campanha e Mensagens (modo prompt manual)
        chips = []
        for i, nome in enumerate(passos):
            n = i + 1
            cor = GREEN if st > n else (PURPLE if st == n else MUTED)
            chips.append(ft.Row([
                ft.Container(content=ft.Text("✓" if st > n else str(n), size=11,
                             color="#ffffff", weight=ft.FontWeight.W_500),
                             width=22, height=22, border_radius=999,
                             bgcolor=cor, alignment=ft.Alignment.CENTER),
                ft.Text(nome, size=11, color=cor, weight=ft.FontWeight.W_500),
            ], spacing=6))
            if i < 3:
                chips.append(ft.Container(width=16, height=1, bgcolor=BORDER))
        return ft.Row(chips, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _iris_render(self):
        st = self.iris["step"]
        corpo = {1: self._iris_step_origem, 2: self._iris_step_form,
                 "prompt": self._iris_step_prompt,
                 3: self._iris_step_msgs, 4: self._iris_step_ok}[st]()
        self._iris_body.content = ft.Column([self._iris_stepper(),
                                             ft.Container(height=6), corpo],
                                            spacing=4, expand=True)
        try:
            self.page.update()
        except Exception:
            pass

    def _iris_goto(self, step):
        self.iris["step"] = step
        self._iris_render()

    # ── Step 1 — Origem ─────────────────────────────────────────────────────
    def _iris_step_origem(self):
        origens = [
            ("chat",   "💬", "Chat livre", "Descrevo do zero"),
            ("todo",   "📋", "TO DO",      "Planejamento semanal"),
            ("image",  "🖼️", "Encarte",    "Extraio de imagem"),
            ("monday", "📅", "Monday",     "Item existente"),
            ("evento", "🎯", "Evento",     "Sorteio, show, desafio"),
        ]
        cards = []
        for oid, ic, lb, ds in origens:
            sel = self.iris["origin"] == oid
            cards.append(ft.Container(
                content=ft.Column([ft.Text(ic, size=18),
                    ft.Text(lb, size=12, weight=ft.FontWeight.W_500,
                            color=PURPLE if sel else TEXT),
                    ft.Text(ds, size=10, color=MUTED, no_wrap=False)], spacing=2),
                on_click=lambda e, o=oid: self._iris_set_origin(o),
                padding=10, border_radius=10, expand=True, ink=True,
                bgcolor=ft.Colors.with_opacity(0.10, PURPLE) if sel else SURFACE,
                border=ft.Border.all(1.5, PURPLE if sel else BORDER)))
        grid = ft.Row(cards, spacing=8)

        painel = self._iris_painel_origem()
        return ft.Column([
            ft.Text("Como você quer iniciar?", size=12, color=MUTED),
            grid,
            ft.Container(painel, padding=ft.Padding.only(top=6)) if painel else ft.Container(),
        ], spacing=10)

    def _iris_set_origin(self, oid):
        self.iris["origin"] = oid
        if oid in ("chat", "evento"):
            self.iris["step"] = 2
        self._iris_render()

    def _iris_linha_click(self, titulo, sub, on_click, cor=PURPLE):
        return ft.Container(
            content=ft.Row([
                ft.Column([ft.Text(titulo, size=12, weight=ft.FontWeight.W_500, color=TEXT, no_wrap=False),
                           ft.Text(sub, size=10, color=MUTED, no_wrap=False)], spacing=1, expand=True),
                ft.Icon(ft.Icons.ARROW_FORWARD, size=15, color=cor),
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            on_click=on_click, ink=True, padding=ft.Padding.symmetric(horizontal=12, vertical=9),
            bgcolor=SURFACE2, border_radius=8)

    def _iris_painel_origem(self):
        o = self.iris["origin"]
        if o == "todo":
            self._iris_c["todo_txt"] = ft.TextField(
                multiline=True, min_lines=5, max_lines=10, text_size=12,
                value=self.iris.get("_todo_txt", ""),
                hint_text="TO DO BOA VISTA 04/05 a 10/05\nABA DIGITAIS\nFEIRÃO DO HORTIFRUTI - 04 e 05/05\n...",
                border_color=BORDER, color=TEXT)
            res = []
            td = self.iris.get("todo")
            if td and td.get("error"):
                res.append(ft.Text("⚠️ " + td["error"], size=11, color=RED, no_wrap=False))
            elif td and td.get("campanhas"):
                res.append(ft.Text(f"{td.get('grupo','?')} · {td.get('periodo','')} · "
                                   f"{len(td['campanhas'])} campanha(s) — escolha uma:",
                                   size=11, color=MUTED))
                for camp in td["campanhas"]:
                    res.append(self._iris_linha_click(
                        camp.get("nome", ""), ", ".join(camp.get("datas", [])),
                        (lambda e, c=camp: self._iris_todo_escolher(c))))
            return self._card(ft.Column([
                ft.Text("Cole o TO DO semanal", size=12, weight=ft.FontWeight.W_500, color=TEXT),
                self._iris_c["todo_txt"],
                self._grad_btn("Analisar TO DO", ft.Icons.AUTO_AWESOME,
                               lambda e: self._iris_parse_todo()),
                *res,
            ], spacing=10))
        if o == "image":
            corpo = [
                ft.Text("Encarte (imagem → ofertas)", size=12, weight=ft.FontWeight.W_500, color=TEXT),
                ft.Row([ft.OutlinedButton("Escolher imagem...", icon=ft.Icons.IMAGE,
                        on_click=lambda e: self.page.run_task(self._iris_pick_encarte))]),
            ]
            path = self.iris.get("encarte_path")
            enc = self.iris.get("encarte")
            if path:
                corpo.append(ft.Text("arquivo: " + os.path.basename(path), size=11, color=TEXT, no_wrap=False))
            if path and enc is None and self.busy:
                corpo.append(ft.Text("🔎 Analisando o encarte com a IA...", size=12, color=PURPLE))
            elif enc and enc.get("error"):
                corpo.append(ft.Text("⚠️ " + enc["error"], size=11, color=RED, no_wrap=False))
            elif enc and enc.get("produtos") is not None:
                prods = enc.get("produtos", [])
                sel = self.iris["prods_sel"]
                cab = " · ".join(x for x in [enc.get("campanha", ""), enc.get("validade", ""),
                                             enc.get("condicoes", "")] if x)
                if cab:
                    corpo.append(ft.Text(cab, size=11, color=MUTED, no_wrap=False))
                corpo.append(ft.Text(f"{len(sel)}/{len(prods)} produto(s) selecionado(s):",
                                     size=11, weight=ft.FontWeight.W_500, color=TEXT))
                linhas = []
                for i, p in enumerate(prods):
                    marcado = i in sel
                    linhas.append(ft.Container(
                        content=ft.Row([
                            ft.Icon(ft.Icons.CHECK_BOX if marcado else ft.Icons.CHECK_BOX_OUTLINE_BLANK,
                                    size=16, color=PURPLE if marcado else MUTED),
                            ft.Text(p.get("nome", ""), size=11, color=TEXT, expand=True, no_wrap=False),
                            ft.Text(f"{p.get('preco','')}/{p.get('unidade','')}", size=11,
                                    weight=ft.FontWeight.W_500, color=PURPLE),
                        ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        on_click=(lambda e, k=i: self._iris_encarte_toggle(k)), ink=True,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                        bgcolor=SURFACE2, border_radius=7))
                corpo.append(ft.Column(linhas, spacing=4, scroll=ft.ScrollMode.AUTO, height=min(260, 44 * max(1, len(prods)))))
                corpo.append(self._grad_btn(f"Usar {len(sel)} produto(s) → Campanha",
                             ft.Icons.ARROW_FORWARD, lambda e: self._iris_encarte_usar()))
            return self._card(ft.Column(corpo, spacing=10))
        if o == "monday":
            self._iris_c["mon_q"] = ft.TextField(hint_text="Nome da campanha...", height=42,
                dense=True, expand=True, border_color=BORDER, color=TEXT, text_size=12,
                value=self.iris.get("_mon_q", ""),
                on_submit=lambda e: self._iris_buscar_monday())
            res = []
            for item in self.iris.get("monday", []):
                sub = " · ".join(x for x in [item.get("data", ""), item.get("canal", ""),
                                             item.get("rede", "")] if x)
                res.append(self._iris_linha_click(item.get("name", ""), sub,
                           (lambda e, it=item: self._iris_monday_escolher(it))))
            return self._card(ft.Column([
                ft.Text("Buscar item no Monday", size=12, weight=ft.FontWeight.W_500, color=TEXT),
                ft.Row([self._iris_c["mon_q"],
                        ft.OutlinedButton("Buscar", icon=ft.Icons.SEARCH,
                                          on_click=lambda e: self._iris_buscar_monday())], spacing=8),
                *res,
            ], spacing=10))
        return None

    # ── Seleção de resultado das origens ────────────────────────────────────
    def _iris_todo_escolher(self, camp):
        datas = camp.get("datas") or []
        self.iris["form"]["nome"] = camp.get("nome", "")
        self.iris["form"]["validade"] = (f"{datas[0]} a {datas[-1]}" if len(datas) > 1
                                         else (datas[0] if datas else ""))
        td = self.iris.get("todo") or {}
        if (td.get("grupo") or "").upper() in iris.GRUPOS:
            self.iris["bandeira"] = td["grupo"].upper()
        self.iris["step"] = 2
        self._iris_render()

    def _iris_encarte_toggle(self, i):
        s = self.iris["prods_sel"]
        s.discard(i) if i in s else s.add(i)
        self._iris_render()

    def _iris_encarte_usar(self):
        enc = self.iris.get("encarte") or {}
        prods = enc.get("produtos", [])
        sel = [prods[i] for i in sorted(self.iris["prods_sel"]) if i < len(prods)]
        f = self.iris["form"]
        f["produtos"] = ", ".join(
            f"{p.get('nome','')} {p.get('preco','')}/{p.get('unidade','')}".strip() for p in sel)
        f["nome"] = f["nome"] or enc.get("campanha", "")
        f["validade"] = f["validade"] or enc.get("validade", "")
        f["extras"] = f["extras"] or enc.get("condicoes", "")
        self.iris["step"] = 2
        self._iris_render()

    def _iris_monday_escolher(self, item):
        foco = item.get("foco", "")
        self.iris["form"].update({
            "nome": item.get("name", ""), "produtos": item.get("mensagem", ""),
            "link": item.get("link", ""), "objetivo": item.get("objetivo", ""),
            "foco": foco if foco in iris.FOCOS else "",
            "extras": (f"Rede: {item.get('rede','')}" if item.get("rede") else "")})
        self.iris["step"] = 2
        self._iris_render()

    # ── Step 1 handlers (TO DO / Encarte / Monday) ──────────────────────────
    def _iris_parse_todo(self):
        if self.busy:
            self._snack("Aguarde o processo atual.", AMBER); return
        txt = (self._iris_c.get("todo_txt").value or "").strip()
        if not txt:
            self._snack("Cole o texto do TO DO.", AMBER); return
        if not iris.tem_ia():
            self._snack("Entre no Claude Code (ou defina a ANTHROPIC_API_KEY) para usar a IA.", AMBER); return
        self.iris["_todo_txt"] = txt          # preserva o texto entre re-renders
        self._set_busy(True)
        self.page.run_thread(self._iris_parse_todo_worker)

    def _iris_parse_todo_worker(self):
        txt = self.iris.get("_todo_txt", "")
        try:
            parsed = iris.parse_todo(txt)
            self.iris["todo"] = parsed
            self.iris["bandeira"] = (parsed.get("grupo") or "MANAUS").upper() \
                if (parsed.get("grupo") or "").upper() in iris.GRUPOS else "MANAUS"
        except Exception as e:
            engine.log.error("❌ Íris/TO DO: %s", e)
            self.iris["todo"] = {"error": str(e)}
        self._set_busy(False)
        self._iris_render()

    async def _iris_pick_encarte(self):
        try:
            files = await self.file_picker.pick_files(
                dialog_title="Encarte (imagem)",
                allowed_extensions=["jpg", "jpeg", "png", "webp"], allow_multiple=False)
        except Exception as ex:
            engine.log.error("❌ Seleção de imagem falhou: %s", ex); return
        if files:
            self.iris["encarte_path"] = files[0].path
            self.iris["encarte"] = None
            self.iris["prods_sel"] = set()
            if not iris.tem_ia():
                self._iris_render()
                self._snack("Entre no Claude Code (ou defina a ANTHROPIC_API_KEY) para extrair o encarte.", AMBER); return
            self._set_busy(True)       # antes do render → o painel mostra "Analisando..."
            self._iris_render()
            self.page.run_thread(self._iris_extrair_worker)

    def _iris_extrair_worker(self):
        try:
            enc = iris.extrair_encarte(self.iris["encarte_path"])
            self.iris["encarte"] = enc
            self.iris["prods_sel"] = set(range(len(enc.get("produtos", []))))
        except Exception as e:
            engine.log.error("❌ Íris/Encarte: %s", e)
            self.iris["encarte"] = {"error": str(e)}
        self._set_busy(False)
        self._iris_render()

    def _iris_buscar_monday(self):
        if self.busy:
            return
        q = (self._iris_c.get("mon_q").value or "").strip()
        if not q:
            self._snack("Digite o nome para buscar.", AMBER); return
        self.iris["_mon_q"] = q            # preserva o termo entre re-renders
        self._set_busy(True)
        self.page.run_thread(lambda: self._iris_buscar_monday_worker(q))

    def _iris_buscar_monday_worker(self, q):
        try:
            self.iris["monday"] = iris.buscar_itens(q)
        except Exception as e:
            engine.log.error("❌ Íris/Monday busca: %s", e)
            self.iris["monday"] = []
        self._set_busy(False)
        self._iris_render()

    # ── Step 2 — Formulário (oferta ou evento) ──────────────────────────────
    def _iris_dd(self, label, valor, opcoes, width=None):
        return ft.Dropdown(label=label, value=valor or None, dense=True, width=width,
                           expand=(width is None), text_size=12,
                           options=[ft.dropdown.Option("")] + [ft.dropdown.Option(o) for o in opcoes])

    def _iris_tf(self, label, valor, hint="", multiline=False):
        return ft.TextField(label=label, value=valor or "", hint_text=hint, dense=True,
                            text_size=12, border_color=BORDER, color=TEXT, expand=True,
                            multiline=multiline, min_lines=3 if multiline else 1,
                            max_lines=6 if multiline else 1)

    def _iris_step_form(self):
        ev = self.iris["origin"] == "evento"
        c = self._iris_c
        if ev:
            e = self.iris["evento"]
            c["ev_nome"] = self._iris_tf("Nome do evento *", e["nome"], "Ex: DESAFIO DEU MATCH")
            c["ev_tipo"] = self._iris_dd("Tipo", e["tipo"], iris.TIPO_EVENTO, width=200)
            c["ev_mec"]  = self._iris_tf("Mecânica * — o que o cliente faz", e["mecanica"],
                                         "Ex: Compre R$300 usando Zeuss, concorra a um prêmio", multiline=True)
            c["ev_premio"] = self._iris_tf("Prêmio / benefício", e["premio"], "Ex: 1 ingresso")
            c["ev_lojas"]  = self._iris_tf("Lojas participantes", e["lojas"], "Ex: Compensa e Coroado")
            c["ev_val"]    = self._iris_tf("Validade", e["validade"], "até 21/04/2026")
            c["ev_link"]   = self._iris_tf("Link", e["link"], "Auto por bandeira")
            c["ev_foco"]   = self._iris_dd("Foco", e["foco"], iris.FOCOS, width=200)
            campos = ft.Column([
                ft.Row([c["ev_nome"], c["ev_tipo"]], spacing=10),
                c["ev_mec"],
                ft.Row([c["ev_premio"], c["ev_lojas"]], spacing=10),
                ft.Row([c["ev_val"], c["ev_link"], c["ev_foco"]], spacing=10),
            ], spacing=10)
        else:
            f = self.iris["form"]
            c["f_nome"] = self._iris_tf("Nome da campanha *", f["nome"], "Ex: PARTIU CHURRAS")
            c["f_foco"] = self._iris_dd("Foco", f["foco"], iris.FOCOS, width=210)
            c["f_mec"]  = self._iris_dd("Mecânica", f["mecanica"], iris.MECANICAS, width=260)
            c["f_obj"]  = self._iris_tf("Objetivo", f["objetivo"], "Ex: Aumentar ticket médio")
            c["f_prod"] = self._iris_tf("Produtos e preços *", f["produtos"],
                                        "Ex: Picanha R$76,95/kg, Costela R$23,95/kg...", multiline=True)
            c["f_val"]  = self._iris_tf("Validade", f["validade"], "até 10/05/2026")
            c["f_link"] = self._iris_tf("Link", f["link"], "Auto por bandeira")
            c["f_extra"] = self._iris_tf("Condições / extras", f["extras"], "Ex: 3x sem juros, lojas BV...")
            campos = ft.Column([
                c["f_nome"],
                ft.Row([c["f_foco"], c["f_mec"]], spacing=10),
                c["f_obj"], c["f_prod"],
                ft.Row([c["f_val"], c["f_link"]], spacing=10),
                c["f_extra"],
            ], spacing=10)

        # Qtd por canal, estilo, bandeira
        c["q_sms"]  = self._iris_dd("Var. SMS", str(self.iris["qtd"]["SMS"]), ["0", "1", "2", "3"], width=110)
        c["q_push"] = self._iris_dd("Var. PUSH", str(self.iris["qtd"]["PUSH"]), ["0", "1", "2", "3"], width=110)
        c["q_wtp"]  = self._iris_dd("Var. WTP", str(self.iris["qtd"]["WTP"]), ["0", "1", "2", "3"], width=110)
        c["estilo"] = self._iris_dd("Estilo", self.iris["estilo"],
                                    [e[1] for e in iris.ESTILOS], width=190)
        c["bandeira"] = self._iris_dd("Bandeira", self.iris["bandeira"],
                                      list(iris.GRUPOS.keys()), width=190)

        tem_cc = iris.tem_claude_code()
        cfg = self._card(ft.Column([
            ft.Text("Variações por canal, estilo e bandeira", size=12,
                    weight=ft.FontWeight.W_500, color=TEXT),
            ft.Row([c["q_sms"], c["q_push"], c["q_wtp"]], spacing=10),
            ft.Row([c["estilo"], c["bandeira"]], spacing=10),
            # Opção recomendada: Claude Code (usa seu login do CC, com Haiku 4.5).
            ft.Row([
                self._grad_btn("Gerar com Claude Code" + ("" if tem_cc else " (indisponível)"),
                               ft.Icons.AUTO_AWESOME, lambda e: self._iris_gerar_cc()),
            ]),
            ft.Text("Recomendado: usa o Claude Code que você já tem logado (Haiku 4.5, "
                    "barato e rápido) — sem precisar de chave de API.",
                    size=10, color=MUTED, italic=True),
            ft.Divider(height=8, color=BORDER),
            ft.Row([
                ft.OutlinedButton("Gerar com API", icon=ft.Icons.BOLT,
                                  on_click=lambda e: self._iris_gerar()),
                ft.OutlinedButton("Gerar prompt p/ Claude", icon=ft.Icons.CONTENT_COPY,
                                  on_click=lambda e: self._iris_gerar_prompt()),
            ], spacing=10),
            ft.Text("Alternativas: 'API' exige ANTHROPIC_API_KEY · 'Prompt' você copia "
                    "e cola no Claude e traz o JSON de volta.", size=10, color=MUTED,
                    italic=True),
        ], spacing=10))

        return ft.Column([
            ft.Row([ft.Text("Evento / Desafio" if ev else "Dados da campanha", size=14,
                            weight=ft.FontWeight.W_500, color=TEXT),
                    ft.Container(expand=True),
                    ft.TextButton("← Voltar", on_click=lambda e: self._iris_goto(1))]),
            self._card(campos), cfg,
        ], spacing=12)

    def _iris_coletar_form(self):
        """Lê os controles do formulário atual para o estado."""
        c = self._iris_c
        if self.iris["origin"] == "evento":
            self.iris["evento"].update({
                "nome": (c["ev_nome"].value or "").strip(), "tipo": c["ev_tipo"].value or "",
                "mecanica": (c["ev_mec"].value or "").strip(), "premio": (c["ev_premio"].value or "").strip(),
                "lojas": (c["ev_lojas"].value or "").strip(), "validade": (c["ev_val"].value or "").strip(),
                "link": (c["ev_link"].value or "").strip(), "foco": c["ev_foco"].value or ""})
        else:
            self.iris["form"].update({
                "nome": (c["f_nome"].value or "").strip(), "foco": c["f_foco"].value or "",
                "mecanica": c["f_mec"].value or "", "objetivo": (c["f_obj"].value or "").strip(),
                "produtos": (c["f_prod"].value or "").strip(), "validade": (c["f_val"].value or "").strip(),
                "link": (c["f_link"].value or "").strip(), "extras": (c["f_extra"].value or "").strip()})
        for k, canal in (("q_sms", "SMS"), ("q_push", "PUSH"), ("q_wtp", "WTP")):
            try:
                self.iris["qtd"][canal] = int(c[k].value or 0)
            except Exception:
                self.iris["qtd"][canal] = 1
        rot = c["estilo"].value or ""
        self.iris["estilo"] = next((e[0] for e in iris.ESTILOS if e[1] == rot), None)
        self.iris["bandeira"] = c["bandeira"].value or "MANAUS"

    def _iris_gerar(self):
        if self.busy:
            self._snack("Aguarde o processo atual.", AMBER); return
        if not iris.tem_chave():
            self._snack("Defina a ANTHROPIC_API_KEY (Configurações) para gerar.", AMBER); return
        self._iris_coletar_form()
        ev = self.iris["origin"] == "evento"
        dados = self.iris["evento"] if ev else self.iris["form"]
        if ev and (not dados["nome"] or not dados["mecanica"]):
            self._snack("Preencha nome e mecânica do evento.", AMBER); return
        if not ev and (not dados["nome"] or not dados["produtos"]):
            self._snack("Preencha nome e produtos da campanha.", AMBER); return
        if max(self.iris["qtd"].values()) < 1:
            self._snack("Escolha ao menos 1 variação em algum canal.", AMBER); return
        self._set_busy(True)
        self.page.run_thread(self._iris_gerar_worker)

    def _iris_preencher_slots(self, out):
        """Distribui as mensagens geradas (out) nos slots, conforme a qtd por canal."""
        def slots(chave, canal):
            n = self.iris["qtd"][canal]
            arr = out.get(chave, [])
            return [{"text": (arr[i] if i < len(arr) else ""), "date": "", "time": ""}
                    for i in range(n)]
        self.iris["slots"] = {"sms": slots("sms", "SMS"), "push": slots("push", "PUSH"),
                              "wtp": slots("wtp", "WTP")}

    def _iris_gerar_worker(self):
        ev = self.iris["origin"] == "evento"
        dados = self.iris["evento"] if ev else self.iris["form"]
        qtd_max = max(1, max(self.iris["qtd"].values()))
        try:
            out = iris.gerar_mensagens(dados, ev, qtd_max, self.iris["estilo"], self.iris["bandeira"])
            self._iris_preencher_slots(out)
            self.iris["step"] = 3
            engine.log.info("✦ Íris: mensagens geradas (API).")
        except Exception as e:
            engine.log.error("❌ Íris/gerar (API): %s", e)
            self._snack(f"Falha ao gerar: {e}", RED)
        self._set_busy(False)
        self._iris_render()

    # ── Geração via Claude Code (CLI local — recomendada) ───────────────────
    def _iris_gerar_cc(self):
        if self.busy:
            self._snack("Aguarde o processo atual.", AMBER); return
        if not iris.tem_claude_code():
            self._snack("Claude Code não encontrado no PATH. Use 'Gerar com API' ou 'Gerar prompt'.", AMBER); return
        self._iris_coletar_form()
        ev = self.iris["origin"] == "evento"
        dados = self.iris["evento"] if ev else self.iris["form"]
        if ev and (not dados["nome"] or not dados["mecanica"]):
            self._snack("Preencha nome e mecânica do evento.", AMBER); return
        if not ev and (not dados["nome"] or not dados["produtos"]):
            self._snack("Preencha nome e produtos da campanha.", AMBER); return
        if max(self.iris["qtd"].values()) < 1:
            self._snack("Escolha ao menos 1 variação em algum canal.", AMBER); return
        self._set_busy(True)
        self.page.run_thread(self._iris_gerar_cc_worker)

    def _iris_gerar_cc_worker(self):
        ev = self.iris["origin"] == "evento"
        dados = self.iris["evento"] if ev else self.iris["form"]
        qtd_max = max(1, max(self.iris["qtd"].values()))
        try:
            out = iris.gerar_via_claude_code(dados, ev, qtd_max, self.iris["estilo"], self.iris["bandeira"])
            self._iris_preencher_slots(out)
            self.iris["step"] = 3
            engine.log.info("✦ Íris: mensagens geradas (Claude Code).")
        except Exception as e:
            engine.log.error("❌ Íris/gerar (Claude Code): %s", e)
            self._snack(f"Falha ao gerar via Claude Code: {e}", RED)
        self._set_busy(False)
        self._iris_render()

    # ── Modo PROMPT (sem API): monta prompt → cola no Claude → traz JSON ─────
    def _iris_gerar_prompt(self):
        self._iris_coletar_form()
        ev = self.iris["origin"] == "evento"
        dados = self.iris["evento"] if ev else self.iris["form"]
        if ev and (not dados["nome"] or not dados["mecanica"]):
            self._snack("Preencha nome e mecânica do evento.", AMBER); return
        if not ev and (not dados["nome"] or not dados["produtos"]):
            self._snack("Preencha nome e produtos da campanha.", AMBER); return
        if max(self.iris["qtd"].values()) < 1:
            self._snack("Escolha ao menos 1 variação em algum canal.", AMBER); return
        qtd_max = max(1, max(self.iris["qtd"].values()))
        self.iris["prompt_gerado"] = iris.montar_prompt(
            dados, ev, qtd_max, self.iris["estilo"], self.iris["bandeira"])
        self.iris["step"] = "prompt"
        self._iris_render()

    def _iris_step_prompt(self):
        c = self._iris_c
        c["prompt_box"] = ft.TextField(
            value=self.iris["prompt_gerado"], multiline=True, min_lines=10, max_lines=20,
            read_only=True, text_size=11, border_color=BORDER, color=TEXT,
            text_style=ft.TextStyle(font_family=MONO))
        c["resp_box"] = ft.TextField(
            multiline=True, min_lines=5, max_lines=14, text_size=11,
            hint_text='Cole aqui a resposta do Claude (o JSON: {"sms":[...],"push":[...],"wtp":[...]})',
            border_color=BORDER, color=TEXT, text_style=ft.TextStyle(font_family=MONO))
        return ft.Column([
            ft.Row([ft.Text("1) Copie o prompt e cole no Claude", size=14,
                            weight=ft.FontWeight.W_500, color=TEXT),
                    ft.Container(expand=True),
                    ft.TextButton("← Voltar", on_click=lambda e: self._iris_goto(2))]),
            self._card(ft.Column([
                ft.Row([ft.Text("Prompt gerado", size=12, weight=ft.FontWeight.W_500, color=TEXT),
                        ft.Container(expand=True),
                        ft.OutlinedButton("Copiar prompt", icon=ft.Icons.CONTENT_COPY,
                                          on_click=lambda e: self._iris_copiar_prompt())]),
                c["prompt_box"],
            ], spacing=8)),
            ft.Text("2) Traga a resposta do Claude de volta", size=14,
                    weight=ft.FontWeight.W_500, color=TEXT),
            self._card(ft.Column([
                c["resp_box"],
                self._grad_btn("Usar resposta → revisar mensagens", ft.Icons.CHECK,
                               lambda e: self._iris_usar_resposta()),
            ], spacing=8)),
        ], spacing=12)

    def _iris_copiar_prompt(self):
        try:
            self.page.run_task(self.page.clipboard.set, self.iris["prompt_gerado"])
            self._snack("Prompt copiado para a área de transferência.", GREEN)
        except Exception:
            self._snack("Selecione o texto do prompt e copie (Ctrl+A, Ctrl+C).", AMBER)

    def _iris_usar_resposta(self):
        txt = (self._iris_c.get("resp_box").value or "").strip()
        if not txt:
            self._snack("Cole a resposta (JSON) do Claude.", AMBER); return
        try:
            out = iris.parse_resposta(txt)
        except Exception as e:
            self._snack(f"Não consegui ler o JSON: {e}", RED); return

        def slots(chave, canal):
            n = self.iris["qtd"][canal]
            arr = out.get(chave, [])
            # se o Claude devolveu menos/mais, ajusta ao nº de variações escolhido
            return [{"text": (arr[i] if i < len(arr) else ""), "date": "", "time": ""}
                    for i in range(n)]
        self.iris["slots"] = {"sms": slots("sms", "SMS"), "push": slots("push", "PUSH"),
                              "wtp": slots("wtp", "WTP")}
        total = sum(len(v) for v in out.values())
        engine.log.info("✦ Íris: resposta do Claude importada (%d mensagem(ns)).", total)
        self.iris["step"] = 3
        self._iris_render()

    # ── Step 3 — Mensagens (editar + enviar) ────────────────────────────────
    def _iris_step_msgs(self):
        self._iris_slot_c = {"sms": [], "push": [], "wtp": []}
        canais = [("sms", "SMS", "💬", RED, 160), ("push", "PUSH", "🔔", BLUE, 160),
                  ("wtp", "WTP API", "📱", GREEN, None)]
        blocos = []
        for chave, canal, ic, cor, mx in canais:
            slots = self.iris["slots"].get(chave, [])
            if not slots:
                continue
            linhas = [ft.Row([ft.Container(width=3, height=15, bgcolor=cor, border_radius=2),
                              ft.Text(f"{canal} · {len(slots)} variação(ões)", size=11,
                                      weight=ft.FontWeight.W_500, color=cor)], spacing=8)]
            for i, s in enumerate(slots):
                tf_txt = ft.TextField(value=s.get("text", ""), multiline=True,
                    min_lines=3, max_lines=8, text_size=12, border_color=BORDER, color=TEXT,
                    label=f"{canal}" + (f" — variação {i+1}" if len(slots) > 1 else "")
                          + (f"  (máx {mx})" if mx else ""))
                tf_data = ft.TextField(label="Data (AAAA-MM-DD)", value=s.get("date", ""),
                    width=170, height=44, dense=True, text_size=12, border_color=BORDER, color=TEXT)
                tf_hora = ft.TextField(label="Hora (HH:MM)", value=s.get("time", ""),
                    width=140, height=44, dense=True, text_size=12, border_color=BORDER, color=TEXT)
                self._iris_slot_c[chave].append((tf_txt, tf_data, tf_hora))
                linhas.append(ft.Column([tf_txt, ft.Row([tf_data, tf_hora], spacing=10)], spacing=6))
            blocos.append(ft.Column(linhas, spacing=8))

        self._iris_c["sendlog"] = ft.Column([], spacing=3)
        acoes = ft.Row([
            ft.OutlinedButton("↺ Regenerar", on_click=lambda e: self._iris_gerar()),
            self._grad_btn(f"Enviar ao Monday · {self.iris['bandeira']}", ft.Icons.SEND,
                           lambda e: self._iris_enviar()),
        ], spacing=10)
        return ft.Column([
            ft.Row([ft.Text("Revise as mensagens", size=14, weight=ft.FontWeight.W_500, color=TEXT),
                    ft.Container(expand=True),
                    ft.TextButton("← Editar dados", on_click=lambda e: self._iris_goto(2))]),
            ft.Column(blocos, spacing=16),
            acoes, self._iris_c["sendlog"],
        ], spacing=12)

    def _iris_enviar(self):
        if self.busy:
            self._snack("Aguarde o processo atual.", AMBER); return
        # coleta os slots editados
        for chave in ("sms", "push", "wtp"):
            novos = []
            for (tf, td, th) in self._iris_slot_c.get(chave, []):
                novos.append({"text": tf.value or "", "date": (td.value or "").strip(),
                              "time": (th.value or "").strip()})
            self.iris["slots"][chave] = novos
        self._set_busy(True)
        self.page.run_thread(self._iris_enviar_worker)

    def _iris_enviar_worker(self):
        ev = self.iris["origin"] == "evento"
        dados = self.iris["evento"] if ev else self.iris["form"]
        base = (dados.get("nome") or ("EVENTO" if ev else "CAMPANHA")).upper()
        bandeira = self.iris["bandeira"]
        group_id = iris.GRUPOS.get(bandeira, {}).get("group_id")
        foco = dados.get("foco", "")
        objetivo = "" if ev else self.iris["form"].get("objetivo", "")
        itens = []
        for chave, canal in (("sms", "SMS"), ("push", "PUSH"), ("wtp", "WTP API")):
            slots = self.iris["slots"].get(chave, [])
            for i, s in enumerate(slots):
                if not (s.get("text") or "").strip():
                    continue
                sufixo = f" V{i+1}" if len(slots) > 1 else ""
                nome = f"{base} - {canal}{sufixo}"
                cv = iris.montar_column_values(canal, s["text"], bandeira, foco=foco,
                        objetivo=objetivo, data=s.get("date", ""), hora=s.get("time", ""))
                itens.append({"nome": nome, "group_id": group_id, "column_values": cv})
        if not itens:
            self._snack("Nenhuma mensagem preenchida para enviar.", AMBER)
            self._set_busy(False); return
        engine.log.info("✦ Íris: criando %d item(ns) no Monday (%s / A FAZER)...", len(itens), bandeira)
        try:
            log = iris.enviar_campanhas(itens)
        except Exception as e:
            engine.log.error("❌ Íris/enviar: %s", e)
            log = [{"nome": it["nome"], "ok": False, "erro": str(e)} for it in itens]
        self.iris["sendlog"] = log
        self._set_busy(False)
        if log and all(l.get("ok") for l in log):
            self.iris["step"] = 4
            self._record_history_iris(base, bandeira, log)
            self._iris_render()
        else:
            self._iris_render()
            self._iris_mostrar_sendlog(log)

    def _iris_mostrar_sendlog(self, log):
        col = self._iris_c.get("sendlog")
        if col is None:
            return
        col.controls.clear()
        for l in log:
            ok = l.get("ok")
            col.controls.append(ft.Row([
                ft.Icon(ft.Icons.CHECK_CIRCLE if ok else ft.Icons.ERROR_OUTLINE,
                        color=GREEN if ok else RED, size=15),
                ft.Text(l["nome"] + ("" if ok else f" — {l.get('erro','falhou')}"),
                        size=11, color=TEXT if ok else RED, no_wrap=False, expand=True),
            ], spacing=7))
        try:
            self.page.update()
        except Exception:
            pass

    def _record_history_iris(self, base, bandeira, log):
        ok = sum(1 for l in log if l.get("ok"))
        self.history.append({
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tipo": "criação (Íris)", "id": "", "referencia": f"{base} · {bandeira}",
            "canal": "", "data": "", "hora": "", "ok": ok == len(log),
            "detalhes": {"bandeira": bandeira, "itens_criados": ok, "total": len(log),
                         "resumo": "\n".join(("✓ " if l.get("ok") else "✗ ") + l["nome"] for l in log)},
        })
        del self.history[:-500]
        self._save_history()

    # ── Step 4 — Sucesso ────────────────────────────────────────────────────
    def _iris_step_ok(self):
        n = sum(1 for l in self.iris["sendlog"] if l.get("ok"))
        return ft.Container(content=ft.Column([
            ft.Text("✦", size=44, color=PURPLE),
            ft.Text("Enviado com sucesso!", size=18, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text(f"{n} item(ns) criado(s) em {self.iris['bandeira']} · status A FAZER · "
                    "datas e horas salvas", size=12, color=MUTED, no_wrap=False,
                    text_align=ft.TextAlign.CENTER),
            ft.Container(height=8),
            ft.Row([self._grad_btn("Nova campanha", ft.Icons.ADD,
                                   lambda e: self._iris_nova()),
                    ], alignment=ft.MainAxisAlignment.CENTER),
        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8),
            alignment=ft.Alignment.CENTER, padding=40)

    def _iris_nova(self):
        self._iris_reset_estado()
        self._iris_render()

    # ── Tela: Frequência (monitoramento de saturação — Fase 2) ─────────────────
    def _freq_tile(self, label, valor, cor):
        return ft.Container(
            content=ft.Column([
                ft.Text(label, size=12, color=MUTED),
                ft.Text(str(valor), size=20, weight=ft.FontWeight.W_500, color=cor),
            ], spacing=2),
            padding=14, bgcolor=SURFACE2, border_radius=10, expand=True,
        )

    def _build_frequencia(self):
        self._freq_body = ft.Container(expand=True)
        self._freq_render()
        return ft.Column([self._freq_body], expand=True)

    def _freq_render(self):
        try:
            import frequencia_engine as freqmod
        except Exception as e:
            self._freq_body.content = ft.Column([
                ft.Text("Frequência de Disparos", size=20, weight=ft.FontWeight.W_500, color=TEXT),
                ft.Text(f"⚠️ Módulo indisponível: {e}", size=12, color=RED),
            ], spacing=10)
            try:
                self.page.update()
            except Exception:
                pass
            return
        self._freqmod = freqmod
        dias, limite = 7, freqmod.LIMITE_SEMANAL

        try:
            stats = freqmod.estatisticas()
            dist = freqmod.distribuicao(dias=dias, limite=limite)
            top = freqmod.top_frequencia(dias=dias, limite=limite, top=30)
            custo7 = freqmod.custo_total(dias=dias)
            exced7 = freqmod.custo_excedente(dias=dias, limite=limite)
            erro = None
        except Exception as e:
            engine.log.error("❌ Frequência: erro ao consultar o painel — %s", e)
            stats = {"linhas": 0, "celulares_distintos": 0, "de": None, "ate": None}
            dist = {"faixas": {"1": 0, "2": 0, "3+": 0}, "total_celulares": 0,
                   "saturados": 0, "limite": limite, "dias": dias}
            top = []
            custo7 = {"disparos": 0, "custo": 0.0, "por_canal": {}, "dias": dias}
            exced7 = {"n_excedentes": 0, "custo_excedente": 0.0, "por_canal": {},
                     "limite": limite, "dias": dias}
            erro = str(e)

        header = ft.Row([
            ft.Icon(ft.Icons.MONITOR_HEART, color=RED, size=22),
            ft.Column([
                ft.Text("Frequência de Disparos", size=20, weight=ft.FontWeight.W_500, color=TEXT),
                ft.Text("Monitoramento de saturação por celular — alerta na extração (antes "
                       "do envio) e custo acoplado à frequência", size=11, color=MUTED, no_wrap=False),
            ], spacing=0, expand=True),
            ft.IconButton(icon=ft.Icons.REFRESH, icon_color=BLUE, tooltip="Atualizar",
                         on_click=lambda e: self._freq_render()),
            ft.OutlinedButton("Expurgar antigos (>90d)", icon=ft.Icons.DELETE_OUTLINE,
                             on_click=lambda e: self._freq_expurgar()),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=10)

        if erro:
            aviso = ft.Text(f"⚠️ {erro}", size=12, color=RED)
        else:
            aviso = ft.Text(
                "Cobertura: reflete só o que é EXTRAÍDO pelo Hermes (PUSH/SMS sempre; "
                "WhatsApp/WTP API só se a base também passar pelo Talos).",
                size=11, color=MUTED, italic=True, no_wrap=False)

        pct = (100.0 * dist["saturados"] / dist["total_celulares"]) if dist["total_celulares"] else 0.0
        periodo = (f"{stats.get('de') or '—'} a {stats.get('ate') or '—'}")
        tiles = ft.Row([
            self._freq_tile("Celulares no log", stats.get("celulares_distintos", 0), BLUE),
            self._freq_tile("Disparos registrados", stats.get("linhas", 0), TEAL),
            self._freq_tile(f"Limite / {dias} dias", limite, AMBER),
            self._freq_tile("Saturados agora", f"{dist['saturados']} ({pct:.1f}%)",
                           RED if dist["saturados"] else GREEN),
        ], spacing=12)

        faixas = dist.get("faixas", {"1": 0, "2": 0, "3+": 0})
        maxv = max(faixas.values()) if faixas.values() else 0
        cor_faixa = {"1": GREEN, "2": AMBER, "3+": RED}
        barras = []
        for k in ("1", "2", "3+"):
            v = faixas.get(k, 0)
            largura = max(4, int(240 * v / maxv)) if maxv else 4
            barras.append(ft.Row([
                ft.Container(width=42, content=ft.Text(f"{k} disp.", size=11, color=MUTED)),
                ft.Container(width=largura, height=16, bgcolor=cor_faixa[k], border_radius=4),
                ft.Text(str(v), size=11, color=TEXT),
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER))
        box_dist = self._card(ft.Column([
            ft.Text(f"Distribuição na janela de {dias} dias", size=13,
                    weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text(f"Período coberto pelo log: {periodo}", size=11, color=MUTED),
            ft.Column(barras, spacing=8),
        ], spacing=10), expand=True)

        linhas_top = []
        if not top:
            linhas_top.append(ft.Text("Nenhum disparo registrado ainda nesta janela.",
                                      size=12, color=MUTED))
        for item in top:
            linhas_top.append(ft.Row([
                ft.Text(item["celular_mascarado"], size=12, color=TEXT, expand=True),
                self._badge(f"{item['n']}x", RED if item["saturado"] else BLUE),
            ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER))
        box_top = self._card(ft.Column([
            ft.Text("Top celulares por frequência (máx. 30)", size=13,
                    weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text("Números mascarados por privacidade — vermelho = já no limite.",
                    size=11, color=MUTED),
            ft.Column(linhas_top, spacing=6, scroll=ft.ScrollMode.AUTO, height=300),
        ], spacing=10), expand=True)

        # ── Fase 3 — Custo acoplado à frequência ────────────────────────────
        pct_exced = (100.0 * exced7["custo_excedente"] / custo7["custo"]) if custo7["custo"] else 0.0
        tiles_custo = ft.Row([
            self._freq_tile(f"Custo total ({dias}d)", f"R$ {custo7['custo']:.2f}", BLUE),
            self._freq_tile("Disparos com custo", custo7["disparos"], TEAL),
            self._freq_tile("Custo excedente (duplicidade)", f"R$ {exced7['custo_excedente']:.2f}",
                           RED if exced7["custo_excedente"] else GREEN),
            self._freq_tile("% do custo é excedente", f"{pct_exced:.1f}%", AMBER),
        ], spacing=12)

        def _linhas_custo(por_canal, cor):
            linhas = []
            for canal, v in sorted(por_canal.items(), key=lambda kv: -kv[1]["custo"]):
                linhas.append(ft.Row([
                    ft.Text(canal, size=12, color=TEXT, expand=True),
                    ft.Text(f"{v['disparos']} disp.", size=11, color=MUTED),
                    ft.Text(f"R$ {v['custo']:.2f}", size=12, weight=ft.FontWeight.W_500, color=cor),
                ], spacing=10))
            if not linhas:
                linhas.append(ft.Text("Nenhum disparo nesta janela.", size=12, color=MUTED))
            return linhas

        box_custo_total = self._card(ft.Column([
            ft.Text(f"Custo por canal ({dias} dias)", size=13, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text("SMS R$0,12 (eMercado) · WhatsApp R$0,60 (Invio) · PUSH sem custo rastreado.",
                    size=11, color=MUTED, no_wrap=False),
            ft.Column(_linhas_custo(custo7["por_canal"], BLUE), spacing=6),
        ], spacing=10), expand=True)

        box_custo_exced = self._card(ft.Column([
            ft.Text(f"Custo em excedente/duplicidade ({dias} dias)", size=13,
                    weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text(f"Disparos além do {limite}º recebido pelo mesmo celular na janela — "
                    "sinal de duplicidade entre campanhas ou baixa prioridade.",
                    size=11, color=MUTED, no_wrap=False),
            ft.Column(_linhas_custo(exced7["por_canal"], RED), spacing=6),
        ], spacing=10), expand=True)

        self._freq_body.content = ft.Column([
            header, aviso, tiles,
            ft.Row([box_dist, box_top], spacing=16, expand=True),
            ft.Divider(height=1, color=BORDER),
            ft.Text("Custo acoplado à frequência", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            tiles_custo,
            ft.Row([box_custo_total, box_custo_exced], spacing=16, expand=True),
        ], spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)
        try:
            self.page.update()
        except Exception:
            pass

    def _freq_expurgar(self):
        self._confirmar(
            "Expurgar registros antigos",
            "Remove do log de frequência os disparos com mais de 90 dias (retenção/LGPD). "
            "Não afeta os disparos recentes. Não tem desfazer.",
            self._freq_expurgar_exec, rotulo="Expurgar")

    def _freq_expurgar_exec(self):
        try:
            n = self._freqmod.expurgar()
            self._snack(f"{n} registro(s) antigo(s) removido(s).", GREEN)
        except Exception as e:
            engine.log.error("❌ Frequência: falha ao expurgar — %s", e)
            self._snack("Falha ao expurgar — veja o console.", RED)
        self._freq_render()

    # ── Tela: Instalação (assistente de configuração p/ computador novo) ───────
    def _build_instalacao(self):
        self._wiz_c = {}
        self._wiz_body = ft.Container(expand=True)
        self._wiz_render()
        return ft.Column([self._wiz_body], expand=True)

    def _wiz_render(self):
        try:
            status = wizard.status_geral()
        except Exception as e:
            self._wiz_body.content = ft.Text(f"⚠️ Assistente indisponível: {e}", size=12, color=RED)
            try:
                self.page.update()
            except Exception:
                pass
            return

        header = ft.Row([
            ft.Icon(ft.Icons.ROCKET_LAUNCH, color=ANIL, size=22),
            ft.Column([
                ft.Text("Instalação do Hermes", size=20, weight=ft.FontWeight.W_500, color=TEXT),
                ft.Text("Configure este computador — só precisa ser feito uma vez por máquina.",
                        size=11, color=MUTED),
            ], spacing=0, expand=True),
            ft.IconButton(icon=ft.Icons.REFRESH, icon_color=BLUE, tooltip="Atualizar status",
                         on_click=lambda e: self._wiz_render()),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=10)

        if status["credenciais_ok"]:
            banner = ft.Container(
                content=ft.Row([ft.Icon(ft.Icons.CHECK_CIRCLE, color=GREEN, size=18),
                    ft.Text("Configuração básica OK — o Hermes está pronto para uso neste "
                           "computador.", size=12, color=GREEN, no_wrap=False)], spacing=8),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                bgcolor=ft.Colors.with_opacity(0.10, GREEN), border_radius=8)
        else:
            faltando = ", ".join(status["credenciais_faltando"])
            banner = ft.Container(
                content=ft.Row([ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, color=AMBER, size=18),
                    ft.Text(f"Configuração pendente: falta preencher {faltando}.",
                            size=12, color=AMBER, no_wrap=False)], spacing=8),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                bgcolor=ft.Colors.with_opacity(0.10, AMBER), border_radius=8)

        # ── 1) Credenciais ───────────────────────────────────────────────────
        linhas_cred = []
        for c in wizard.CREDENCIAIS:
            atual = wizard.valor_atual(c["var"])
            tf = ft.TextField(
                label=c["label"] + (" *" if c["obrigatorio"] else ""),
                password=c["senha"], can_reveal_password=c["senha"],
                hint_text=("já configurado — deixe em branco para manter" if atual
                          else ("obrigatório" if c["obrigatorio"] else "opcional")),
                dense=True, text_size=12, border_color=BORDER, color=TEXT, expand=True)
            self._wiz_c[c["var"]] = tf
            selo = self._badge("configurado", GREEN) if atual else (
                   self._badge("obrigatório — faltando", RED) if c["obrigatorio"]
                   else self._badge("não configurado", MUTED))
            linhas_cred.append(ft.Column([
                ft.Row([tf, selo], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Text(c["ajuda"], size=10, color=MUTED, no_wrap=False),
            ], spacing=3))

        box_cred = self._card(ft.Column([
            ft.Text("1 · Credenciais", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text(f"{status['credenciais_configuradas']}/{status['credenciais_total']} já "
                    "configuradas neste computador. Ficam salvas como variável de ambiente do "
                    "usuário do Windows (mesmo mecanismo que o Hermes já usa hoje) — não é "
                    "preciso reabrir o programa depois de salvar.",
                    size=11, color=MUTED, no_wrap=False),
            ft.Column(linhas_cred, spacing=12),
            self._grad_btn("Salvar credenciais preenchidas", ft.Icons.SAVE,
                           lambda e: self._wiz_salvar_credenciais()),
        ], spacing=10))

        # ── 2) Chrome de depuração ───────────────────────────────────────────
        itens_chrome = []
        if status["chrome_instalado"]:
            itens_chrome.append(ft.Row([ft.Icon(ft.Icons.CHECK_CIRCLE, color=GREEN, size=15),
                ft.Text("Google Chrome encontrado neste computador.", size=12, color=TEXT)], spacing=6))
        else:
            itens_chrome.append(ft.Row([ft.Icon(ft.Icons.CANCEL, color=RED, size=15),
                ft.Text("Google Chrome NÃO encontrado — instale antes de continuar.",
                        size=12, color=RED, no_wrap=False)], spacing=6))
        if status["atalho_existe"]:
            itens_chrome.append(ft.Row([ft.Icon(ft.Icons.CHECK_CIRCLE, color=GREEN, size=15),
                ft.Text(f"Atalho 'Talos.lnk' já existe na Área de Trabalho.", size=12, color=TEXT)],
                spacing=6))
        else:
            itens_chrome.append(ft.Row([ft.Icon(ft.Icons.INFO_OUTLINE, color=AMBER, size=15),
                ft.Text("Atalho 'Talos.lnk' ainda não foi criado.", size=12, color=AMBER)], spacing=6))
        itens_chrome.append(ft.Row([
            ft.Icon(ft.Icons.CHECK_CIRCLE if status["chrome_debug_ativo"] else ft.Icons.INFO_OUTLINE,
                    color=GREEN if status["chrome_debug_ativo"] else MUTED, size=15),
            ft.Text("Chrome de depuração ativo agora (porta 9222)." if status["chrome_debug_ativo"]
                   else "Chrome de depuração não está aberto agora (normal se ainda não usou o atalho).",
                   size=12, color=TEXT if status["chrome_debug_ativo"] else MUTED, no_wrap=False),
        ], spacing=6))

        box_chrome = self._card(ft.Column([
            ft.Text("2 · Chrome de depuração (Qlik, CMS e eMercado)", size=14,
                    weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text("O Hermes reaproveita a sessão de um Chrome dedicado (perfil próprio, não "
                    "é o seu Chrome do dia a dia) para falar com o Qlik, o CMS Zeuss e o "
                    "eMercado. Crie o atalho, abra-o e faça login UMA VEZ em cada um — o "
                    "Hermes reaproveita essa sessão daqui em diante.",
                    size=11, color=MUTED, no_wrap=False),
            ft.Column(itens_chrome, spacing=6),
            ft.Row([
                ft.OutlinedButton("Criar/recriar atalho 'Talos.lnk'", icon=ft.Icons.DESKTOP_WINDOWS,
                                 on_click=lambda e: self._wiz_criar_atalho()),
                ft.OutlinedButton("Verificar conexão agora", icon=ft.Icons.WIFI_TETHERING,
                                 on_click=lambda e: self._wiz_render()),
            ], spacing=10),
        ], spacing=10))

        # ── 3) Testes de conectividade ───────────────────────────────────────
        box_testes = self._card(ft.Column([
            ft.Text("3 · Testes de conexão", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Text("Os resultados aparecem no console abaixo.", size=11, color=MUTED),
            ft.Row([
                ft.OutlinedButton("Testar Monday", icon=ft.Icons.CLOUD_DONE,
                                 on_click=lambda e: self.testar_monday()),
                ft.OutlinedButton("Testar Qlik", icon=ft.Icons.CLOUD_DONE,
                                 on_click=lambda e: self.testar_qlik()),
            ], spacing=10),
        ], spacing=10))

        mini_console = self._console_box_mini(dedicado=True, attr="_wiz_console_lv")
        right = ft.Column([
            ft.Row([ft.Icon(ft.Icons.TERMINAL, color=GREEN, size=16),
                    ft.Text("Console ao vivo", size=13, color=MUTED)], spacing=7),
            mini_console,
        ], spacing=10, expand=True)

        left = ft.Column([banner, box_cred, box_chrome, box_testes], spacing=14,
                         expand=True, scroll=ft.ScrollMode.AUTO)

        self._wiz_body.content = ft.Column([
            header,
            ft.Row([ft.Container(left, expand=3), ft.Container(right, expand=2)],
                  spacing=16, expand=True),
        ], spacing=14, expand=True)
        try:
            self.page.update()
        except Exception:
            pass

    def _wiz_salvar_credenciais(self):
        salvos = []
        for c in wizard.CREDENCIAIS:
            tf = self._wiz_c.get(c["var"])
            valor = (tf.value or "").strip() if tf else ""
            if valor and wizard.salvar_credencial(c["var"], valor):
                salvos.append(c["label"])
        if salvos:
            engine.log.info("🔑 Instalação: %d credencial(is) salva(s) — %s",
                           len(salvos), ", ".join(salvos))
            self._snack(f"{len(salvos)} credencial(is) salva(s).", GREEN)
        else:
            self._snack("Nenhum campo novo preenchido.", AMBER)
        # atualiza o indicador de pendência na sidebar sem reconstruir tudo
        try:
            self._wiz_pendente = not wizard.status_geral()["credenciais_ok"]
        except Exception:
            pass
        self._wiz_render()

    def _wiz_criar_atalho(self):
        r = wizard.criar_atalho_chrome()
        if r.get("ok"):
            engine.log.info("🔗 Instalação: atalho criado em %s", r["caminho"])
            self._snack("Atalho criado! Abra-o e faça login no Qlik/CMS/eMercado.", GREEN)
        else:
            engine.log.error("❌ Instalação: falha ao criar o atalho — %s", r.get("erro"))
            self._snack(f"Falha ao criar o atalho: {r.get('erro')}", RED)
        self._wiz_render()

    # ── Tela: Configurações ─────────────────────────────────────────────────────
    def _build_config(self):
        def linha_env(nome):
            val = engine.os.environ.get(nome, "")
            ok = bool(val) and val != "SEU_TOKEN_AQUI"
            mostrado = (val[:4] + "•" * 8 + val[-4:]) if (ok and len(val) > 12) else ("definido" if ok else "(não definido)")
            return ft.Row([
                ft.Icon(ft.Icons.CHECK_CIRCLE if ok else ft.Icons.ERROR_OUTLINE,
                        color=GREEN if ok else RED, size=18),
                ft.Text(nome, size=13, color=TEXT, width=190),
                ft.Text(mostrado, size=12, color=MUTED, font_family=MONO),
            ], spacing=10)

        env_card = self._card(ft.Column([
            ft.Text("Variáveis de ambiente", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Divider(height=1, color=BORDER),
            linha_env("MONDAY_API_TOKEN"),
            linha_env("CMS_USER"),
            linha_env("CMS_PASSWORD"),
            ft.Text("As credenciais ficam nas variáveis de usuário do Windows — o app só lê.",
                    size=11, color=MUTED, italic=True),
        ], spacing=10))

        ids_card = self._card(ft.Column([
            ft.Text("IDs e caminhos", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Divider(height=1, color=BORDER),
            self._kv("Board Monday", str(getattr(engine, "BOARD_ID", "—"))),
            self._kv("App Qlik", str(getattr(engine, "APP_ID", "—"))),
            self._kv("Pasta de trabalho", str(BASE_DIR)),
        ], spacing=8))

        testes_card = self._card(ft.Column([
            ft.Text("Testes de conexão", size=14, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Divider(height=1, color=BORDER),
            ft.Row([
                ft.OutlinedButton("Testar Monday", icon=ft.Icons.CABLE,
                                  on_click=lambda e: self.testar_monday()),
                ft.OutlinedButton("Testar Qlik (Chrome 9222)", icon=ft.Icons.CABLE,
                                  on_click=lambda e: self.testar_qlik()),
            ], spacing=10),
        ], spacing=10))

        header = ft.Text("Configurações", size=20, weight=ft.FontWeight.W_500, color=TEXT)
        return ft.Column([header, env_card, ids_card, testes_card],
                         spacing=14, scroll=ft.ScrollMode.AUTO, expand=True)

    def _kv(self, k, v):
        return ft.Row([
            ft.Text(k, size=13, color=MUTED, width=150),
            ft.Text(v, size=12, color=TEXT, font_family=MONO, selectable=True),
        ], spacing=10)

    # ── Tela: Histórico ─────────────────────────────────────────────────────────
    def _build_historico(self):
        header = ft.Row([
            ft.Text("Histórico de execuções", size=20, weight=ft.FontWeight.W_500, color=TEXT),
            ft.Container(expand=True),
            ft.OutlinedButton("Limpar histórico", icon=ft.Icons.DELETE_OUTLINE,
                              on_click=lambda e: self._limpar_historico()),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER)
        self.hist_busca = ft.TextField(
            hint_text="Buscar por campanha, canal, data, mensagem...",
            prefix_icon=ft.Icons.SEARCH, height=44, dense=True, expand=True,
            border_color=BORDER, focused_border_color=BLUE, color=TEXT, text_size=13,
            on_change=lambda e: self._refresh_historico())
        busca = ft.Row([
            self.hist_busca,
            ft.TextButton("Limpar busca", on_click=lambda e: self._hist_limpar_busca()),
        ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        dica = ft.Text("Clique em uma campanha para ver os dados inseridos no agendamento "
                       "(CMS/eMercado) e conferir inconsistências.", size=11, color=MUTED)
        self.hist_col = ft.Column([], spacing=8, scroll=ft.ScrollMode.AUTO, expand=True)
        self._preencher_historico()   # popula sem chamar page.update (ainda não montado)
        return ft.Column([header, busca, dica, self.hist_col], spacing=12, expand=True)

    def _hist_limpar_busca(self):
        if self.hist_busca is not None:
            self.hist_busca.value = ""
        self._refresh_historico()

    # ── Logging → console ────────────────────────────────────────────────────
    def on_log(self, nivel: int, msg: str):
        # buffer mestre (histórico completo, sobrevive à troca de abas)
        self.log_lines.append((nivel, msg))
        if len(self.log_lines) > 800:
            del self.log_lines[:len(self.log_lines) - 800]
        # consoles montados agora
        for lv in self.console_sinks:
            lv.controls.append(self._console_text(nivel, msg))
            if len(lv.controls) > 800:
                del lv.controls[:len(lv.controls) - 800]
        # progresso a partir de "X/Y linhas"
        self._talvez_progresso(msg)
        # Coalescer: page.update() por LINHA de log era o gargalo da UI em
        # extrações grandes. Máx ~7 updates/s; o fim do processo (_set_busy)
        # garante o flush final.
        agora = time.monotonic()
        if agora - self._last_ui_update < 0.15:
            return
        self._last_ui_update = agora
        try:
            self.page.update()
        except Exception:
            pass

    def _talvez_progresso(self, msg: str):
        if self.progress is None or not self.busy:
            return
        if "linhas lidas" in msg or "linha(s) extraída" in msg:
            import re
            m = re.search(r"(\d+)\s*/\s*(\d+)", msg)
            if m:
                lidas, total = int(m.group(1)), int(m.group(2))
                if total > 0:
                    self.progress.value = min(1.0, lidas / total)

    # ── Ações: buscar/atualizar lista ──────────────────────────────────────────
    def atualizar(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER)
            return
        # busy DURANTE a busca: duplo clique disparava duas threads concorrentes
        # mutando a fila, e dava para iniciar um processo no meio do refresh.
        self._set_busy(True)
        self.page.run_thread(self._atualizar_worker)

    def _atualizar_worker(self):
        try:
            engine.log.info("🔄 Buscando campanhas (PLANEJADO CRM + BASE ANALISADA)...")
            camps = engine.buscar_campanhas_fila() or []
            # Ordena pela Data do disparo em ordem crescente (mais próxima primeiro).
            # data vem "YYYY-MM-DD" (lexicográfica = cronológica); vazias vão pro fim.
            camps.sort(key=lambda c: (c.get("data") or "9999-99-99"))
            self.campaigns = {c["id"]: c for c in camps}
            self.selected_ids.clear()
            self._render_lista(camps)
            self._atualizar_stats()
            engine.log.info("✅ %d campanha(s) carregada(s).", len(camps))
        except Exception as e:
            engine.log.error("❌ Falha ao buscar campanhas: %s", e)
        finally:
            self._set_busy(False)   # idempotente quando chamado via refresh_after

    def _render_lista(self, camps):
        self.lista_col.controls.clear()
        if not camps:
            self.lista_col.controls.append(
                ft.Container(
                    content=ft.Text("Nenhuma campanha PLANEJADO CRM ou BASE ANALISADA encontrada.",
                                    size=13, color=MUTED),
                    padding=20, alignment=ft.Alignment.CENTER,
                )
            )
            return
        for c in camps:
            self.lista_col.controls.append(self._linha_campanha(c))

    def _linha_campanha(self, c):
        cid = c["id"]
        ref = c.get("referencia") or c.get("nome") or cid
        meta = " · ".join(x for x in [c.get("canal", ""), c.get("grupo", "")] if x)
        cluster = (c.get("cluster") or "").strip().replace("\n", " ")
        if len(cluster) > 90:
            cluster = cluster[:90] + "…"

        # Data do disparo (Monday "YYYY-MM-DD" → "DD/MM/YYYY")
        data_raw = (c.get("data") or "").strip()
        try:
            data_fmt = datetime.strptime(data_raw, "%Y-%m-%d").strftime("%d/%m/%Y") if data_raw else "—"
        except ValueError:
            data_fmt = data_raw or "—"

        # Status traduzido para a fila + volume quando a base já existe
        status_crm = (c.get("status_crm") or "").upper()
        info_controls = [
            ft.Text(ref, size=13, color=TEXT, no_wrap=False),
            ft.Text(meta, size=11, color=MUTED),
            ft.Row([
                ft.Icon(ft.Icons.CALENDAR_MONTH, size=13, color=BLUE),
                ft.Text(f"Disparo: {data_fmt}", size=11, color=BLUE),
            ], spacing=5),
        ]
        if "BASE ANALISADA" in status_crm:
            badge_txt, badge_cor = "Pronto para agendar", GREEN
            vol = (c.get("volume") or "").strip()
            if vol:
                info_controls.append(
                    ft.Row([
                        ft.Icon(ft.Icons.GROUPS_OUTLINED, size=13, color=TEAL),
                        ft.Text(f"Volume da base: {vol}", size=11, color=TEAL),
                    ], spacing=5)
                )
        else:
            badge_txt, badge_cor = "Aguardando base", AMBER
        if cluster:
            info_controls.append(
                ft.Text(cluster, size=11, color=ft.Colors.with_opacity(0.8, MUTED)))

        # Tooltip com a mensagem da campanha (coluna Mensagem do Monday), mostrada
        # ao passar o mouse por cima da linha.
        msg = (c.get("mensagem") or "").strip()
        dica = f"Mensagem:\n{msg}" if msg else "(sem mensagem cadastrada nesta campanha)"

        chk = ft.Checkbox(value=(cid in self.selected_ids), fill_color=BLUE,
                          on_change=lambda e, i=cid: self._toggle(i, e.control.value))
        return ft.Container(
            content=ft.Row([
                chk,
                ft.Column(info_controls, spacing=2, expand=True),
                self._badge(badge_txt, badge_cor),
            ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.START),
            padding=ft.Padding.symmetric(horizontal=10, vertical=9),
            bgcolor=SURFACE2, border_radius=10,
            data=cid,   # liga a linha ao id da campanha (para marcação por canal)
            tooltip=dica,   # mensagem da campanha ao passar o cursor
        )

    def _toggle(self, cid, valor):
        if valor:
            self.selected_ids.add(cid)
        else:
            self.selected_ids.discard(cid)
        self._atualizar_stats()
        self.page.update()

    def _aplicar_selecao_visual(self):
        """Reflete self.selected_ids nos checkboxes da lista."""
        if not self.lista_col:
            return
        for cont in self.lista_col.controls:
            cid = getattr(cont, "data", None)
            row = getattr(cont, "content", None)
            if cid and row and hasattr(row, "controls") and row.controls:
                chk = row.controls[0]
                if isinstance(chk, ft.Checkbox):
                    chk.value = cid in self.selected_ids
        self._atualizar_stats()
        self.page.update()

    def _marcar_todas(self, valor):
        self.selected_ids = set(self.campaigns.keys()) if valor else set()
        self._aplicar_selecao_visual()

    def _marcar_status(self, status_alvo):
        """Seleciona apenas as campanhas do status informado.
        'PLANEJADO' → Aguardando base | 'BASE ANALISADA' → Pronto para agendar."""
        chave = status_alvo.strip().upper()
        rotulo = "Aguardando base" if "PLANEJADO" in chave else "Pronto para agendar"
        self.selected_ids = {cid for cid, c in self.campaigns.items()
                             if chave in (c.get("status_crm") or "").strip().upper()}
        self._aplicar_selecao_visual()
        engine.log.info("» %d campanha(s) '%s' marcada(s).", len(self.selected_ids), rotulo)

    def _atualizar_stats(self):
        planejadas = sum(1 for c in self.campaigns.values()
                         if "PLANEJADO" in (c.get("status_crm") or "").upper())
        analisadas = sum(1 for c in self.campaigns.values()
                         if "BASE ANALISADA" in (c.get("status_crm") or "").upper())
        self.stat_vals["planejadas"].value = str(planejadas)
        self.stat_vals["analisadas"].value = str(analisadas)
        self.stat_vals["selecionadas"].value = str(len(self.selected_ids))
        hoje = datetime.now().strftime("%Y-%m-%d")
        # "Enviadas hoje" = somente campanhas AGENDADAS (após o agendamento), não extrações.
        enviadas = sum(1 for h in self.history
                       if h.get("ok") and h.get("tipo") == "agendamento"
                       and h.get("ts", "").startswith(hoje))
        self.stat_vals["enviadas"].value = str(enviadas)

    # ── Ações: processar selecionadas (extrai e/ou agenda por status) ────────────
    def executar(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER)
            return
        ids = [i for i in self.campaigns if i in self.selected_ids]
        if not ids:
            self._snack("Selecione ao menos uma campanha.", AMBER)
            return
        # Separa por status NO MOMENTO do clique. As que estão "Aguardando base"
        # (PLANEJADO CRM) vão para extração; as que JÁ estão "Pronto para agendar"
        # (BASE ANALISADA) vão para agendamento. Como a separação é feita aqui,
        # uma campanha extraída AGORA não entra na lista de agendamento deste processo.
        extrair_ids = [i for i in ids
                       if "PLANEJADO" in (self.campaigns[i].get("status_crm") or "").upper()]
        agendar_ids = [i for i in ids
                       if "BASE ANALISADA" in (self.campaigns[i].get("status_crm") or "").upper()]
        self._set_busy(True)
        self.page.run_thread(
            lambda: self._run_async(self._processar_selecionadas_async(extrair_ids, agendar_ids)))

    async def _processar_selecionadas_async(self, extrair_ids, agendar_ids):
        engine.log.info("🚀 Processando seleção: %d para extrair, %d para agendar.",
                        len(extrair_ids), len(agendar_ids))

        # ── 1) EXTRAÇÕES (Aguardando base → Qlik) ────────────────────────────────
        if extrair_ids:
            engine.log.info("\n%s\n📥 ETAPA 1 — EXTRAÇÃO DE BASES (%d)", "═" * 56, len(extrair_ids))
            engine.log.info("🍪 Capturando cookies do Chrome...")
            cookies = await engine.capturar_cookies_do_chrome()
            if not cookies:
                engine.log.error("Sem cookies — abra o Chrome com --remote-debugging-port=9222 e logue no Qlik.")
            else:
                for cid in extrair_ids:
                    if self.cancelar:
                        engine.log.warning("⏹️  Extração interrompida."); break
                    camp = self.campaigns.get(cid)
                    if not camp:
                        continue
                    engine.log.info("\n%s", "─" * 56)
                    engine.log.info("📌 [extrair] %s [%s]", camp.get("referencia", cid), cid)
                    ok = False
                    for _auth in (1, 2):  # 1 tentativa de re-login se a sessão expirar
                        try:
                            ok = await engine.processar_campanha(camp, cookies, forcar=False)
                            break
                        except asyncio.CancelledError:
                            engine.log.warning("⏹️  Cancelado durante a extração de %s.", cid)
                            raise
                        except engine.QlikSessionExpired:
                            if _auth == 1:
                                engine.log.warning("🔑 Sessão Qlik expirada — relogando no Chrome de debug...")
                                novos = await engine.capturar_cookies_do_chrome(forcar_login=True)
                                if novos:
                                    cookies = novos  # vale também para as próximas campanhas
                                continue
                            engine.log.error("❌ Não consegui renovar a sessão do Qlik — relogue no hub manualmente.")
                        except Exception as e:
                            engine.log.error("❌ %s", e)
                            break
                    engine.log.info("   %s", "✅ Base extraída" if ok else "❌ Falhou")
                    self._record_history("extração", camp, ok)

        # ── 2) AGENDAMENTOS (Pronto para agendar) — roteado por canal ────────────
        # PUSH → CMS Zeuss | SMS → eMercado (Gestor de Campanhas).
        # Apenas as que JÁ eram BASE ANALISADA ao clicar — nunca as recém-extraídas.
        if agendar_ids:
            engine.log.info("\n%s\n📅 ETAPA 2 — AGENDAMENTO (%d)", "═" * 56, len(agendar_ids))
            for cid in agendar_ids:
                if self.cancelar:
                    engine.log.warning("⏹️  Agendamento interrompido."); break
                camp = self.campaigns.get(cid)
                if not camp:
                    continue
                canal = (camp.get("canal") or "").strip().upper()
                engine.log.info("\n%s", "─" * 56)
                engine.log.info("📌 [agendar · %s] %s [%s]", canal or "?", camp.get("referencia", cid), cid)
                camp.pop("_envio", None)   # zera comprovante anterior (registro fiel ao que foi inserido agora)
                ok = False
                try:
                    if canal == "SMS":
                        # Fluxo validado: finaliza (clica em 'Criar Campanha') e o
                        # motor atualiza o status no Monday para ENVIADO.
                        ok = await engine.processar_agendamento_sms(camp, finalizar=True)
                    else:
                        ok = await engine.processar_agendamento_cms(camp)
                except asyncio.CancelledError:
                    engine.log.warning("⏹️  Cancelado durante o agendamento de %s.", cid)
                    raise
                except Exception as e:
                    engine.log.error("❌ %s", e)
                engine.log.info("   %s", "✅ OK" if ok else "❌ Falhou")
                self._record_history("agendamento", camp, ok)

        engine.log.info("\n%s\n🏁 Processo concluído.", "═" * 56)

    def buscar_campanhas(self):
        """Busca e lista a fila: campanhas PLANEJADO CRM + BASE ANALISADA (não processa)."""
        self.atualizar()   # o guard (com aviso) já está no atualizar()

    def parar_extracao(self):
        """Cancela o processo em andamento — inclusive no meio de uma campanha."""
        if not self.busy:
            return
        self.cancelar = True
        engine.log.warning("⏹️  Parada solicitada — encerrando assim que possível...")
        if self.btn_parar:
            self.btn_parar.disabled = True
            try:
                self.page.update()
            except Exception:
                pass
        loop, task = self._worker_loop, self._worker_task
        if loop is not None and task is not None and not task.done():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except Exception:
                pass


    def _cv_inicio(self):
        if self.volume_result:
            self.volume_result.value = "consultando..."
            self.volume_result.color = MUTED
            self.page.update()
        self._set_busy(True)

    def consultar_volume(self):
        """Consulta o volume — detecta se a entrada é um ID (só dígitos) ou um cluster."""
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER)
            return
        entrada = (self.cv_entrada.value or "").strip()
        if not entrada:
            self._snack("Digite um cluster ou um ID de campanha.", AMBER)
            return
        canal = (self.cv_canal.value or "PUSH").strip()
        self._cv_inicio()
        if entrada.isdigit():
            # É um ID de campanha existente
            self.page.run_thread(lambda: self._run_async(
                self._consultar_volume_async(cid=entrada, canal_limite=canal), refresh_after=False))
        else:
            # É um cluster digitado — usa a Bandeira escolhida
            bandeira = (self.cv_bandeira.value or "MANAUS").strip()
            camp = {"id": "(consulta)", "cluster": entrada, "grupo": bandeira,
                    "canal": canal, "referencia": "consulta manual"}
            self.page.run_thread(lambda: self._run_async(
                self._consultar_volume_async(camp=camp, canal_limite=canal), refresh_after=False))

    def _run_async(self, coro, refresh_after: bool = True):
        """Roda uma corrotina do motor numa thread com loop próprio (Windows/Playwright).

        Mantém referência ao loop e à task para que 'Parar Extração' possa cancelar
        de verdade — inclusive no meio de uma campanha — via call_soon_threadsafe.
        refresh_after=False pula a recarga da fila (ex.: consulta de volume, read-only).
        """
        loop = None
        try:
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            task = loop.create_task(coro)
            self._worker_loop = loop
            self._worker_task = task
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            engine.log.warning("⏹️  Processo interrompido pelo operador.")
        except Exception as e:
            engine.log.error("❌ Erro inesperado: %s", e)
        finally:
            self._worker_loop = None
            self._worker_task = None
            if loop is not None:
                try:
                    loop.close()
                except Exception:
                    pass
            self._set_busy(False)
            # Após o processo, recarrega a fila para refletir os novos status e
            # volumes (ex.: 'Aguardando base' → 'Pronto para agendar' + volume),
            # sem o operador precisar clicar em 'Buscar Campanhas' de novo.
            if refresh_after:
                try:
                    engine.log.info("🔄 Atualizando a fila com os dados pós-processo...")
                    self._atualizar_worker()
                except Exception as e:
                    engine.log.warning("⚠️  Não consegui atualizar a fila após o processo: %s", e)

    def _set_volume_result(self, txt, cor):
        if self.volume_result is not None:
            self.volume_result.value = txt
            self.volume_result.color = cor
            try:
                self.page.update()
            except Exception:
                pass

    async def _consultar_volume_async(self, cid=None, camp=None, canal_limite="PUSH"):
        # camp pode vir pronto (cluster digitado + Bandeira) ou ser buscado por ID.
        if camp is None:
            engine.log.info("📊 Consultando volume da campanha %s...", cid)
            camp = engine.buscar_campanha_por_id(cid)
            if not camp:
                engine.log.error("Campanha %s não encontrada no Monday.", cid)
                self._set_volume_result("não encontrada", RED)
                return
        else:
            engine.log.info("📊 Consultando volume do cluster digitado (Bandeira: %s)...",
                            camp.get("grupo", "?"))
        # Usa o Canal escolhido no painel para o Alto Grau/limite (consistente com o resultado).
        camp = dict(camp)
        camp["canal"] = canal_limite
        engine.log.info("   Canal para Alto Grau/limite: %s", canal_limite)
        engine.log.info("🍪 Capturando cookies do Chrome...")
        cookies = await engine.capturar_cookies_do_chrome()
        if not cookies:
            engine.log.error("Sem cookies — abra o Chrome (9222) e logue no Qlik.")
            self._set_volume_result("sem Qlik", RED)
            return
        engine.log.info("📌 %s · cluster: %s",
                        camp.get("referencia", camp.get("id", "")), camp.get("cluster", ""))
        resultado = None
        for _auth in (1, 2):
            try:
                resultado = await engine.consultar_volume_cluster(camp, cookies)
                break
            except engine.QlikSessionExpired:
                if _auth == 1:
                    engine.log.warning("🔑 Sessão Qlik expirada — relogando...")
                    novos = await engine.capturar_cookies_do_chrome(forcar_login=True)
                    if novos:
                        cookies = novos
                    continue
                engine.log.error("❌ Não consegui renovar a sessão do Qlik.")
            except Exception as e:
                engine.log.error("❌ %s", e)
                break
        # resultado = (volume_final, alto_grau_aplicado) — o volume JÁ vem capado se
        # o Alto Grau foi acionado (volume real que seria extraído nesse canal).
        if isinstance(resultado, tuple):
            vol, alto_grau = resultado
            fmt = f"{vol:,}".replace(",", ".")
            faixa = getattr(engine, "VOLUME_ALVO", {}).get((canal_limite or "").upper())
            limite = faixa[1] if faixa else None
            lim_fmt = f"{limite:,}".replace(",", ".") if limite else "?"
            if alto_grau:
                txt = f"Volume: {fmt} · {canal_limite} (Alto Grau aplicado — teto {lim_fmt})"
                cor = AMBER
            elif limite:
                txt = f"Volume: {fmt} · {canal_limite} (dentro do limite {lim_fmt})"
                cor = TEAL
            else:
                txt = f"Volume: {fmt}"
                cor = TEAL
            engine.log.info("📊 %s", txt)
            self._set_volume_result(txt, cor)
        else:
            engine.log.error("❌ Não foi possível consultar o volume.")
            self._set_volume_result("falhou", RED)

    # ── Testes de conexão ───────────────────────────────────────────────────────
    def testar_monday(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER)
            return
        # busy também nos TESTES: eles abrem o CDP do Chrome (9222) — iniciar uma
        # extração no meio disputaria a mesma sessão de debug.
        self._set_busy(True)
        self.page.run_thread(self._testar_monday_worker)

    def _testar_monday_worker(self):
        try:
            engine.log.info("🔌 Testando Monday API...")
            camps = engine.buscar_campanhas_planejadas() or []
            engine.log.info("✅ Monday OK — %d campanha(s) PLANEJADO CRM.", len(camps))
            self._snack("Monday conectado.", GREEN)
        except Exception as e:
            engine.log.error("❌ Monday falhou: %s", e)
            self._snack("Falha no Monday — veja o console.", RED)
        finally:
            self._set_busy(False)

    def testar_qlik(self):
        if self.busy:
            self._snack("Há um processo em andamento — aguarde terminar.", AMBER)
            return
        self._set_busy(True)
        self.page.run_thread(lambda: self._run_async_simple(self._testar_qlik_async()))

    def _run_async_simple(self, coro):
        try:
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass
            asyncio.run(coro)
        except Exception as e:
            engine.log.error("❌ %s", e)
        finally:
            self._set_busy(False)

    async def _testar_qlik_async(self):
        engine.log.info("🔌 Testando Qlik (Chrome porta 9222)...")
        cookies = await engine.capturar_cookies_do_chrome()
        if not cookies:
            engine.log.error("❌ Sem cookies — Chrome não está com --remote-debugging-port=9222 ou não logado.")
            self._snack("Qlik: sem cookies.", RED)
            return
        cliente = engine.QlikEngineClient(cookies)
        ok = await cliente.connect()
        if ok:
            engine.log.info("🎉 Qlik OK — Engine API acessível!")
            await cliente.desconectar()
            self._snack("Qlik conectado.", GREEN)
            self._set_conn(True)
        else:
            engine.log.error("❌ Qlik não acessível.")
            self._snack("Qlik inacessível.", RED)
            self._set_conn(False)

    # ── Estado / utilidades ─────────────────────────────────────────────────────
    def _set_busy(self, valor: bool):
        self.busy = valor
        if valor:
            self.cancelar = False
        # action_btn e btn_buscar são Containers em gradiente: além de bloquear o
        # clique (disabled), reduzimos a opacidade para indicar desabilitado.
        if self.action_btn:
            self.action_btn.disabled = valor
            self.action_btn.opacity = 0.45 if valor else 1.0
        if self.btn_buscar:
            self.btn_buscar.disabled = valor
            self.btn_buscar.opacity = 0.45 if valor else 1.0
        if self.btn_parar:
            self.btn_parar.disabled = not valor
        if self.cv2_btn_rodar is not None:
            self.cv2_btn_rodar.disabled = valor
            self.cv2_btn_rodar.opacity = 0.45 if valor else 1.0
        if self.cv2_btn_monday is not None:
            self.cv2_btn_monday.disabled = valor
            self.cv2_btn_monday.opacity = 0.45 if valor else 1.0
        if self.progress:
            self.progress.visible = valor
            if valor:
                self.progress.value = None  # indeterminado até achar X/Y
            else:
                self.progress.value = 0
        try:
            self.page.update()
        except Exception:
            pass
        if not valor:
            self._refresh_historico()

    def _set_conn(self, ok: bool):
        if self.conn_dot is None:
            return
        self.conn_dot.bgcolor = GREEN if ok else RED
        self.conn_text.value = "Qlik conectado" if ok else "Qlik indisponível"
        self.conn_text.color = TEXT if ok else RED
        try:
            self.page.update()
        except Exception:
            pass

    def _snack(self, texto, cor=BLUE):
        # Feedback transitório vai para o console (sempre visível e independente
        # da API de SnackBar, que mudou entre versões do Flet).
        nivel = logging.INFO if cor in (GREEN, BLUE, TEAL) else logging.WARNING
        engine.log.log(nivel, "» %s", texto)

    def _limpar_console(self):
        self.log_lines.clear()
        for lv in self.console_sinks:
            lv.controls.clear()
        self.page.update()

    def _salvar_log(self):
        try:
            linhas = [msg for _nivel, msg in self.log_lines]
            destino = BASE_DIR / f"talos_log_{datetime.now():%Y%m%d_%H%M%S}.txt"
            destino.write_text("\n".join(linhas), encoding="utf-8")
            engine.log.info("💾 Log salvo: %s", destino.name)
            self._snack(f"Log salvo: {destino.name}", GREEN)
        except Exception as e:
            engine.log.error("❌ Não consegui salvar o log: %s", e)

    # ── Histórico (persistência simples em JSON) ────────────────────────────────
    def _load_history(self) -> list[dict]:
        try:
            if HISTORY_FILE.exists():
                return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
        return []

    def _save_history(self):
        try:
            HISTORY_FILE.write_text(json.dumps(self.history[-500:], ensure_ascii=False, indent=2),
                                    encoding="utf-8")
        except Exception:
            pass

    def _record_history(self, tipo, camp, ok):
        # comprovante do que foi inserido no CMS/eMercado (preenchido pelo motor)
        detalhes = dict(camp.get("_envio") or {})
        # Fase 2 — alerta de excesso (frequência): calculado na extração, antes do envio.
        freq = camp.get("_freq_alerta")
        if freq:
            n, tot = freq.get("n_saturados", 0), freq.get("total", 0)
            lim, dias = freq.get("limite"), freq.get("dias")
            pct = 100.0 * n / tot if tot else 0.0
            detalhes["alerta_frequencia"] = (
                f"{n}/{tot} celulares ({pct:.1f}%) já tinham ≥{lim} disparos nos últimos {dias} dias"
                if n else f"nenhum celular saturado (limite {lim}/{dias}d)")
        self.history.append({
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tipo": tipo,
            "id": camp.get("id", ""),
            "referencia": camp.get("referencia") or camp.get("nome") or camp.get("id", ""),
            "canal": camp.get("canal", ""),
            "data": camp.get("data", ""),
            "hora": camp.get("hora", ""),
            "ok": bool(ok),
            "detalhes": detalhes,
        })
        del self.history[:-500]   # trim em memória (o arquivo já era cortado a 500)
        self._save_history()

    # Rótulos amigáveis para os campos do comprovante de envio (Histórico detalhado)
    _ENVIO_LABELS = {
        "canal": "Canal", "parceiro": "Parceiro", "rede": "Rede",
        "tipo_mensagem": "Tipo de mensagem", "tipo_operacao": "Tipo de operação",
        "tipo_envio": "Tipo de envio", "data": "Data", "hora": "Hora",
        "nome": "Nome", "hora_inicio": "Hora início", "data_fim": "Data fim",
        "hora_fim": "Hora fim", "provedor": "Provedor", "audiencia": "Audiência",
        "base": "Base", "volume": "Volume da base", "mensagem": "Mensagem",
        # relatório consolidado da Conversão (motor Hipátia)
        "campanhas": "Campanhas", "gravadas": "Gravadas no Monday",
        "falhas": "Falhas", "resumo": "Resumo por campanha",
        # alerta de frequência (Fase 2 — monitoramento de saturação)
        "alerta_frequencia": "Alerta de frequência",
    }
    # Ordem de exibição por canal
    _ENVIO_ORDEM = {
        "PUSH": ["data", "hora", "rede", "tipo_envio", "tipo_mensagem", "tipo_operacao",
                 "parceiro", "base", "volume", "mensagem"],
        "SMS":  ["nome", "data", "hora_inicio", "data_fim", "hora_fim", "provedor",
                 "audiencia", "base", "volume", "mensagem"],
    }

    def _hist_match(self, h, termo):
        if not termo:
            return True
        partes = [str(h.get(k, "")) for k in ("referencia", "canal", "tipo", "id", "data", "hora")]
        partes += [str(v) for v in (h.get("detalhes") or {}).values()]
        return termo in " ".join(partes).lower()

    def _hist_card(self, h):
        ok = h.get("ok")
        det = h.get("detalhes") or {}
        tipo = h.get("tipo", "")
        canal = (h.get("canal") or "").upper()
        cabecalho = ft.Row([
            ft.Icon(ft.Icons.CHECK_CIRCLE if ok else ft.Icons.CANCEL,
                    color=GREEN if ok else RED, size=18),
            ft.Column([
                ft.Text(h.get("referencia", ""), size=13, color=TEXT, no_wrap=False),
                ft.Text(f"{h.get('ts','')} · {tipo} · {canal or '—'}", size=11, color=MUTED),
            ], spacing=2, expand=True),
            self._badge("OK" if ok else "Falhou", GREEN if ok else RED),
            ft.Icon(ft.Icons.EXPAND_MORE, color=MUTED, size=18),
        ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)

        # Corpo de detalhes
        linhas = []
        if det:
            ordem = self._ENVIO_ORDEM.get(canal, list(det.keys()))
            chaves = [k for k in ordem if k in det] + [k for k in det if k not in ordem]
            for k in chaves:
                rotulo = self._ENVIO_LABELS.get(k, k)
                valor = str(det.get(k, ""))
                multi = (k == "mensagem")
                linhas.append(ft.Row([
                    ft.Text(f"{rotulo}:", size=12, color=MUTED, width=130, no_wrap=False),
                    ft.Text(valor, size=12, color=TEXT, no_wrap=False,
                            selectable=True, expand=True),
                ], spacing=8,
                   vertical_alignment=ft.CrossAxisAlignment.START if multi else ft.CrossAxisAlignment.CENTER))
        elif tipo == "agendamento":
            linhas.append(ft.Text("Detalhes não registrados (agendamento anterior a esta "
                                  "atualização, ou falhou antes de preencher o formulário).",
                                  size=12, color=AMBER, no_wrap=False))
        else:
            linhas.append(ft.Text("Sem detalhes de envio para este tipo de execução.",
                                  size=12, color=MUTED, no_wrap=False))

        corpo = ft.Container(
            content=ft.Column(linhas, spacing=5),
            visible=False,
            padding=ft.Padding.only(left=28, top=8, right=8, bottom=4),
        )

        def _toggle(e):
            corpo.visible = not corpo.visible
            # Flet 0.85: a propriedade do ft.Icon é `icon` (`.name` era API antiga
            # e virava atributo solto — o chevron nunca alternava)
            cabecalho.controls[-1].icon = (ft.Icons.EXPAND_LESS if corpo.visible
                                           else ft.Icons.EXPAND_MORE)
            self.page.update()

        return ft.Container(
            content=ft.Column([
                ft.Container(content=cabecalho, on_click=_toggle, ink=True),
                corpo,
            ], spacing=0),
            padding=ft.Padding.symmetric(horizontal=12, vertical=9),
            bgcolor=SURFACE2, border_radius=10,
        )

    def _preencher_historico(self):
        """Popula a coluna do histórico SEM atualizar a página (usado no build)."""
        if self.hist_col is None:
            return
        self.hist_col.controls.clear()
        termo = ((self.hist_busca.value or "").strip().lower()
                 if self.hist_busca is not None else "")
        itens = [h for h in reversed(self.history[-300:]) if self._hist_match(h, termo)]
        if not itens:
            txt = ("Nenhuma execução registrada ainda." if not self.history
                   else f"Nenhuma campanha encontrada para “{termo}”.")
            self.hist_col.controls.append(
                ft.Container(content=ft.Text(txt, size=13, color=MUTED), padding=20))
            return
        for h in itens:
            self.hist_col.controls.append(self._hist_card(h))

    def _refresh_historico(self):
        # só reconstrói os cards se a aba Histórico estiver montada AGORA —
        # era trabalho inútil (até 300 cards) a cada fim de processo em outra aba
        if getattr(self, "_nav_sel", None) != 5:
            return
        self._preencher_historico()
        try:
            self.page.update()
        except Exception:
            pass

    def _limpar_historico(self):
        self._confirmar("Limpar histórico",
                        "Apagar TODO o histórico de execuções (incl. comprovantes de envio)? "
                        "Não tem desfazer.",
                        self._limpar_historico_exec, rotulo="Limpar")

    def _limpar_historico_exec(self):
        self.history = []
        self._save_history()
        self._refresh_historico()
        self._atualizar_stats()
        self.page.update()

    # ── Arranque ────────────────────────────────────────────────────────────────
    def _abrir_atalho_inicial(self):
        """Compat: delega para a função de módulo (a abertura já roda no main,
        ANTES da janela do Hermes — mantido caso algo ainda chame o método)."""
        _abrir_atalho_chrome()

    def _abrir_atalho_inicial_legado(self):
        try:
            if not os.path.exists(CHROME_ATALHO):
                engine.log.warning("⚠️  Atalho não encontrado: %s", CHROME_ATALHO)
                return
            # 'start /min' lança o alvo do atalho minimizado; CREATE_NO_WINDOW
            # evita qualquer flash de janela do cmd.
            subprocess.Popen(
                ["cmd", "/c", "start", "/min", "", CHROME_ATALHO],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            engine.log.info("🔗 Abrindo atalho (minimizado): %s", CHROME_ATALHO)
        except Exception as e:
            engine.log.error("❌ Não consegui abrir o atalho: %s", e)

    def start(self):
        engine.log.info("🐈‍⬛ Hermes pronto. Clique em 'Buscar Campanhas' para listar a fila (PLANEJADO CRM + BASE ANALISADA).")
        # O atalho do Chrome (Talos.lnk) já foi aberto no main(), ANTES da janela.


def _hwnds_chrome() -> set:
    """Conjunto de handles de janelas Chrome VISÍVEIS (classe Chrome_WidgetWin_1
    com título). Usado para descobrir a janela recém-aberta do Talos.lnk."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    achados: set = set()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if cls.value == "Chrome_WidgetWin_1" and user32.GetWindowTextLengthW(hwnd) > 0:
                achados.add(hwnd)
        return True

    user32.EnumWindows(_cb, 0)
    return achados


def _minimizar_chrome_novo(antes: set):
    """Espera a janela do Chrome de debug abrir e a MINIMIZA (o Chrome ignora o
    'start /min' e restaura o estado salvo, em tela cheia). Minimiza só as janelas
    que NÃO existiam antes do lançamento — não mexe em outros Chrome já abertos."""
    import ctypes
    SW_MINIMIZE = 6
    user32 = ctypes.windll.user32
    for _ in range(40):        # até ~10s (o Chrome demora a criar a janela)
        time.sleep(0.25)
        try:
            novos = _hwnds_chrome() - antes
            if novos:
                for hwnd in novos:
                    user32.ShowWindow(hwnd, SW_MINIMIZE)
                engine.log.info("🔽 Janela do Chrome (Talos.lnk) minimizada.")
                return
        except Exception:
            return


def _abrir_atalho_chrome():
    """Abre o atalho do Chrome (porta de debug) e o MINIMIZA logo em seguida.
    Chamado ANTES de construir a janela do Hermes (ordem Talos.lnk → Hermes).
    O Chrome precisa continuar rodando (o CDP depende dele) — por isso minimiza
    em vez de fechar: você ainda alcança a aba do Qlik se precisar logar manual."""
    import threading
    try:
        if not os.path.exists(CHROME_ATALHO):
            engine.log.warning("⚠️  Atalho não encontrado: %s", CHROME_ATALHO)
            return
        try:
            antes = _hwnds_chrome()          # janelas Chrome já abertas (não mexer)
        except Exception:
            antes = set()
        subprocess.Popen(
            ["cmd", "/c", "start", "", CHROME_ATALHO],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        engine.log.info("🔗 Abrindo atalho: %s", CHROME_ATALHO)
        # minimiza em background para não travar o arranque do Hermes
        threading.Thread(target=_minimizar_chrome_novo, args=(antes,), daemon=True).start()
    except Exception as e:
        engine.log.error("❌ Não consegui abrir o atalho: %s", e)


# ─── Entradas ──────────────────────────────────────────────────────────────────
def main(page: ft.Page):
    app = TalosApp(page)
    app.start()


def _check():
    """Smoke test: constrói a UI sem abrir janela, para validar a API do Flet."""
    class _FakeWindow:
        width = height = min_width = min_height = 0

    class _FakePage:
        def __init__(self):
            self.controls = []
            self.services = []
            self.window = _FakeWindow()
        def add(self, *a): self.controls.extend(a)
        def update(self): pass
        def run_thread(self, *a, **k): pass
        def run_task(self, *a, **k): pass
        def open(self, *a, **k): pass

    p = _FakePage()
    app = TalosApp.__new__(TalosApp)
    app.page = p
    app.campaigns = {}; app.selected_ids = set()
    app.busy = False; app.cancelar = False; app.history = []
    app._worker_loop = None; app._worker_task = None
    app.log_lines = []; app.console_sinks = []
    app._central_cache = None; app._mini_console_lv = None; app._conv_console_lv = None
    app.lista_col = None; app.stat_vals = {}
    app.conn_text = None; app.conn_dot = None; app.action_btn = None
    app.btn_buscar = None; app.btn_parar = None
    app.progress = None
    app.hist_col = None; app.hist_busca = None; app._last_ui_update = 0.0
    app.file_picker = None
    app.cv2_primaria = None; app.cv2_secundarias = []; app.cv2_ua = None
    app.cv2_lbl_prim = None; app.cv2_lbl_sec = None; app.cv2_lbl_ua = None
    app.cv2_result = None; app.cv2_btn_rodar = None
    app.cv2_data_ini = None; app.cv2_data_fim = None; app.cv2_btn_monday = None
    app.iris = None; app._iris_body = None; app._iris_c = {}; app._iris_slot_c = {}
    app._freq_body = None; app._freqmod = None
    app._wiz_body = None; app._wiz_c = {}; app._wiz_console_lv = None; app._wiz_pendente = False
    app._setup_page()
    app._build()
    app._attach_logging()
    # exercita TODOS os builders de aba (pega erros de construção)
    app._build_console()
    grim = app._build_grimorio()
    mk = app._build_marcadores()
    app._mk_testar()  # com input vazio (no-op) só para validar referências
    conv = app._build_conversao()
    freq_v = app._build_frequencia()      # painel de saturação (Fase 2)
    n_freq = len(freq_v.controls)
    app._freq_render()                    # re-render idempotente (pega erros de construção)
    # NÃO chama _freq_expurgar() aqui — o fallback do _confirmar chamaria expurgar()
    # de verdade contra o frequencia.db real (mesmo pasta do projeto), efeito colateral
    # indesejado num smoke test. A lógica de expurgar já é testada isoladamente.
    wiz_v = app._build_instalacao()       # assistente de instalação
    n_wiz = len(wiz_v.controls)
    app._wiz_render()                     # re-render idempotente
    app._wiz_salvar_credenciais()         # todos os campos vazios → no-op seguro (não grava nada)
    # NÃO chama _wiz_criar_atalho() aqui — criaria um .lnk de verdade na Área de
    # Trabalho real como efeito colateral do smoke test. criar_atalho_chrome()
    # já foi validado isoladamente (fora do _check).
    iris_v = app._build_iris()            # step 1 (origem)
    n_iris = len(iris_v.controls)
    app._iris_set_origin("chat")          # → step 2 (formulário oferta)
    # exercita os painéis das origens COM resultados sintéticos (pega erros de render)
    app._iris_set_origin("todo")
    app.iris["todo"] = {"grupo": "MANAUS", "periodo": "01/07 a 07/07",
                        "campanhas": [{"nome": "FEIRÃO", "datas": ["2026-07-01", "2026-07-02"]}]}
    app._iris_render()
    app._iris_set_origin("image")
    app.iris["encarte_path"] = "x/enc.jpg"
    app.iris["encarte"] = {"campanha": "OFERTAS", "validade": "ate 07/07", "condicoes": "",
                           "produtos": [{"nome": "Picanha", "preco": "R$76,95", "unidade": "kg"}]}
    app.iris["prods_sel"] = {0}
    app._iris_render()
    app._iris_set_origin("monday")
    app.iris["monday"] = [{"id": "1", "name": "CAMPANHA X", "data": "2026-07-01",
                           "canal": "PUSH", "rede": "NE MAO", "mensagem": "oi", "foco": "OFERTA",
                           "objetivo": "", "link": ""}]
    app._iris_render()
    app._iris_set_origin("evento")        # → step 2 (formulário evento)
    app.iris["prompt_gerado"] = "PROMPT DE TESTE"
    app.iris["step"] = "prompt"; app._iris_render()   # step prompt (modo sem API)
    app.iris["slots"] = {"sms": [{"text": "t", "date": "", "time": ""}],
                         "push": [], "wtp": []}
    app._iris_goto(3)                     # step 3 (mensagens)
    app._iris_goto(4)                     # step 4 (sucesso)
    app._iris_nova()                      # reset
    app._cv2_render_sec()                 # render da lista de secundárias (vazia)
    app._cv2_mostrar_resultado({          # render do resultado com dados sintéticos
        "gravados": 1, "falhas": 1,
        "resultados": [
            {"arquivo": "2026-06-24 - PUSH - NE BV - C - cl - 11540451287.xlsx",
             "canal": "PUSH", "data_usada": "2026-06-24", "clientes": 12,
             "faturamento": 3456.78, "cashback": 120.5, "atendimentos": 14,
             "universo": None, "gravado": True, "erro": None},
            {"arquivo": "ruim.csv", "canal": "?", "erro": "sem data", "gravado": False},
        ],
        "ua": [{"rede": "NE BV", "data": "2026-06-24", "push": 5000, "status": "gravado"}],
    })
    app._build_config()
    # histórico detalhado: injeta entradas sintéticas (PUSH/SMS) e exercita os cards
    app.history = [
        {"ts": "2026-06-24 18:00:00", "tipo": "agendamento", "id": "1",
         "referencia": "TORCIDA NOVA ERA - PETISCO", "canal": "PUSH",
         "data": "2026-06-24", "hora": "18:00", "ok": True,
         "detalhes": {"canal": "PUSH", "parceiro": "Nova Era", "rede": "Nova Era Boa Vista",
                      "tipo_mensagem": "Dica Zeuss", "tipo_operacao": "Msg Avulsa",
                      "tipo_envio": "push", "data": "24/06/2026", "hora": "18:00",
                      "mensagem": "Aproveite os petiscos!", "base": "camp_1.csv", "volume": 24282}},
        {"ts": "2026-06-24 18:05:00", "tipo": "agendamento", "id": "2",
         "referencia": "FEIRÃO HORTIFRUTI", "canal": "SMS", "data": "2026-06-24",
         "hora": "09:00", "ok": True,
         "detalhes": {"canal": "SMS", "nome": "FEIRÃO HORTIFRUTI", "data": "24/06/2026",
                      "hora_inicio": "09:00", "data_fim": "24/06/2026", "hora_fim": "22:00",
                      "provedor": "SMS Marketing Short", "audiencia": "FEIRÃO HORTIFRUTI",
                      "base": "camp_2.csv", "volume": 18000, "mensagem": "Feirão hoje!"}},
        {"ts": "2026-06-24 17:00:00", "tipo": "extração", "id": "3",
         "referencia": "Antiga sem detalhe", "canal": "PUSH", "ok": False, "detalhes": {}},
    ]
    app._build_historico()
    n_hist = len(app.hist_col.controls)
    app.hist_busca.value = "petisco"; app._preencher_historico()
    n_hist_busca = len(app.hist_col.controls)
    n_grim = len(grim.controls)
    n_mk = len(mk.controls)
    n_conv = len(conv.controls)
    # exercita render de linhas (planejado e base analisada) e badge
    app._linha_campanha({"id": "1", "referencia": "Teste", "canal": "PUSH",
                         "grupo": "G", "cluster": "x" * 200,
                         "status_crm": "PLANEJADO CRM"})
    app._linha_campanha({"id": "2", "referencia": "Teste 2", "canal": "PUSH",
                         "grupo": "G", "cluster": "y", "volume": "24.282",
                         "status_crm": "BASE ANALISADA"})
    app._render_lista([])
    app.on_log(logging.INFO, "linha de teste 1/2 linhas lidas")
    print("CHECK OK — raiz:", len(p.controls), "| grimório:", n_grim, "| marcadores tela:", n_mk,
          "| conversão:", n_conv, "| frequência:", n_freq, "| instalação:", n_wiz,
          "| íris:", n_iris, "| histórico:", n_hist, "(busca:", n_hist_busca, ") |",
          len(app.console_sinks), "console(s) |",
          len(engine.carregar_bookmarks()), "marcadores.")


if __name__ == "__main__":
    if "--check" in sys.argv:
        _check()
    else:
        # Abre o Talos.lnk (Chrome de debug) ANTES do ft.run — este lança a janela
        # do Hermes e só depois chama main(page). Assim a ordem é Talos.lnk → Hermes.
        _abrir_atalho_chrome()
        ft.run(main)
