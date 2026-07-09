@echo off
REM ── Hermes (app) — lançador VISÍVEL / DEBUG ──────────────────────────────────
REM Mostra o Prompt com os logs de inicialização. Útil quando algo falha ao abrir.
REM
REM Para o uso NORMAL (sem janela de Prompt), use o Hermes.vbs — ele abre o app
REM oculto, via pythonw, e o Chrome (atalho Talos.lnk) já sobe minimizado.
REM ─────────────────────────────────────────────────────────────────────────────
REM %~dp0 = pasta deste .bat (portável — funciona em qualquer conta/computador)
cd /d "%~dp0"
python talos_app.py %*
