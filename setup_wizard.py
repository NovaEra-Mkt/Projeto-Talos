#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
ASSISTENTE DE INSTALAÇÃO — setup_wizard.py
===========================================

Ajuda a configurar o Hermes num computador NOVO: credenciais, atalho do
Chrome de depuração (CDP, usado pelo Qlik/CMS/eMercado) e testes de conexão.

Sem armazenamento de segredo próprio: usa o MESMO mecanismo que o resto do
Hermes já usa — variáveis de ambiente do usuário, lidas via `os.environ.get`
em talos_engine_api.py/iris_engine.py. `setx` é o comando nativo do Windows
para persistir env vars de usuário (grava em HKCU\\Environment — processos
NOVOS já leem sozinhos; o processo atual precisa também `os.environ[...] =`
para não exigir reiniciar o Hermes para testar).

Este módulo é só LÓGICA (sem UI) — a tela "Instalação" vive em talos_app.py,
no mesmo padrão dos outros motores (iris_engine, hipatia_engine, ...).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).parent

# ─── Credenciais lidas pelos motores via variável de ambiente ──────────────
# (ver os.environ.get em talos_engine_api.py / iris_engine.py — os nomes
# abaixo têm que casar exatamente com os que o motor lê.)
CREDENCIAIS = [
    {"var": "MONDAY_API_TOKEN", "label": "Monday — API Token",
     "obrigatorio": True, "senha": True,
     "ajuda": "No Monday: avatar (canto superior direito) → Administração → API → "
              "gerar/copiar o token. Sem isso, NENHUM motor do Hermes funciona."},
    {"var": "CMS_USER", "label": "CMS Zeuss — usuário (e-mail)",
     "obrigatorio": False, "senha": False,
     "ajuda": "Login em cms.zeussapp.com.br. Recomendado — necessário para agendar PUSH."},
    {"var": "CMS_PASSWORD", "label": "CMS Zeuss — senha",
     "obrigatorio": False, "senha": True,
     "ajuda": "Senha do mesmo login acima."},
    {"var": "QLIK_USER", "label": "Qlik — usuário (opcional)",
     "obrigatorio": False, "senha": False,
     "ajuda": "Só ajuda no relogin automático quando a sessão expira. Sem isso, "
              "você faz login manual (uma vez) na janela do Chrome de depuração."},
    {"var": "QLIK_PASSWORD", "label": "Qlik — senha (opcional)",
     "obrigatorio": False, "senha": True,
     "ajuda": "Idem acima — usado só se a sessão expirar e precisar relogar sozinho."},
    {"var": "GC_USER", "label": "eMercado (SMS) — usuário (opcional)",
     "obrigatorio": False, "senha": False,
     "ajuda": "Guardado só como referência — o login automático é bloqueado pela "
              "plataforma; o login é manual (uma vez) na janela do Chrome de depuração."},
    {"var": "GC_PASSWORD", "label": "eMercado (SMS) — senha (opcional)",
     "obrigatorio": False, "senha": True,
     "ajuda": "Idem acima — referência apenas."},
    {"var": "ANTHROPIC_API_KEY", "label": "Anthropic API Key (opcional — motor Íris)",
     "obrigatorio": False, "senha": True,
     "ajuda": "Só necessário se você NÃO for usar o Claude Code para gerar mensagens "
              "na Íris. Com o Claude Code instalado e logado, pode deixar em branco."},
]


def valor_atual(var: str) -> str:
    """Valor hoje configurado (vazio se ausente ou for o placeholder padrão)."""
    v = os.environ.get(var, "")
    return "" if v in ("", "SEU_TOKEN_AQUI") else v


def salvar_credencial(var: str, valor: str) -> bool:
    """
    Persiste `valor` como variável de ambiente do USUÁRIO (setx — sobrevive a
    reinícios e vale para processos futuros) e aplica no processo ATUAL
    (os.environ) para testar sem precisar reabrir o Hermes.
    """
    valor = (valor or "").strip()
    if not valor:
        return False
    os.environ[var] = valor
    try:
        subprocess.run(["setx", var, valor], capture_output=True, text=True,
                       timeout=15, check=False)
        return True
    except Exception:
        return False


def status_credenciais() -> dict:
    """{'ok': bool, 'faltando_obrigatorias': [labels], 'total_configuradas': n}"""
    faltando = [c["label"] for c in CREDENCIAIS if c["obrigatorio"] and not valor_atual(c["var"])]
    total = sum(1 for c in CREDENCIAIS if valor_atual(c["var"]))
    return {"ok": not faltando, "faltando_obrigatorias": faltando,
            "total_configuradas": total, "total": len(CREDENCIAIS)}


# ─── Desktop do usuário (cobre também Desktop redirecionado p/ OneDrive) ────
def pasta_desktop() -> Path:
    try:
        import winreg
        chave = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, chave) as k:
            val, _ = winreg.QueryValueEx(k, "Desktop")
            if val:
                return Path(os.path.expandvars(val))
    except Exception:
        pass
    return Path.home() / "Desktop"


# ─── Chrome de depuração (CDP porta 9222) — usado por Qlik/CMS/eMercado ────
CHROME_CANDIDATOS = [
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
]

# Perfil DEDICADO do Chrome de depuração — não usa o perfil normal do usuário,
# para não conflitar com o Chrome do dia a dia e para guardar as sessões
# (Qlik/CMS/eMercado) de forma isolada e persistente entre execuções.
PASTA_PERFIL_DEBUG = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Hermes" / "ChromeDebugProfile"


def localizar_chrome() -> "str | None":
    for c in CHROME_CANDIDATOS:
        p = os.path.expandvars(c)
        if os.path.exists(p):
            return p
    return None


def caminho_atalho_chrome() -> Path:
    return pasta_desktop() / "Talos.lnk"


def atalho_existe() -> bool:
    return caminho_atalho_chrome().exists()


def criar_atalho_chrome() -> dict:
    """Cria (ou recria) o atalho 'Talos.lnk' na Área de Trabalho, apontando para
    o Chrome com a porta de depuração (9222) e um perfil dedicado do Hermes."""
    chrome = localizar_chrome()
    if not chrome:
        return {"ok": False, "erro": "Google Chrome não encontrado neste computador. "
                                     "Instale o Chrome e tente de novo."}
    try:
        PASTA_PERFIL_DEBUG.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return {"ok": False, "erro": f"não consegui criar a pasta de perfil: {e}"}

    destino = caminho_atalho_chrome()
    args = f'--remote-debugging-port=9222 --user-data-dir="{PASTA_PERFIL_DEBUG}"'
    # PowerShell (WScript.Shell COM) cria o .lnk sem precisar de nenhuma lib nova.
    ps = (
        "$s = New-Object -ComObject WScript.Shell;"
        f"$sc = $s.CreateShortcut('{destino}');"
        f"$sc.TargetPath = '{chrome}';"
        f"$sc.Arguments = '{args}';"
        f"$sc.IconLocation = '{chrome},0';"
        f"$sc.WorkingDirectory = '{Path(chrome).parent}';"
        "$sc.Save()"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=20)
        if destino.exists():
            return {"ok": True, "caminho": str(destino)}
        return {"ok": False, "erro": (r.stderr or r.stdout or "falha desconhecida ao criar o atalho").strip()[:300]}
    except Exception as e:
        return {"ok": False, "erro": str(e)}


def chrome_debug_ativo(timeout: float = 2.0) -> bool:
    """O Chrome de depuração (porta 9222) já está aberto e respondendo agora?"""
    try:
        import requests
        r = requests.get("http://127.0.0.1:9222/json/version", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def status_geral() -> dict:
    """Panorama completo para a tela do assistente."""
    cred = status_credenciais()
    return {
        "credenciais_ok": cred["ok"],
        "credenciais_faltando": cred["faltando_obrigatorias"],
        "credenciais_configuradas": cred["total_configuradas"],
        "credenciais_total": cred["total"],
        "chrome_instalado": localizar_chrome() is not None,
        "atalho_existe": atalho_existe(),
        "chrome_debug_ativo": chrome_debug_ativo(),
    }
