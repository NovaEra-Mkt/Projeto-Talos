@echo off
REM ── Atalho de invocação do Talos ─────────────────────────────────────────────
REM Encapsula: cd na pasta correta + chamada ao script + repasse de argumentos.
REM Uso:
REM   talos                            → roda todas as campanhas PLANEJADO CRM
REM   talos --campanha 11943264736     → roda uma campanha específica
REM   talos --campanha ID --forcar     → ignora status (não atualiza Monday)
REM   talos --bookmarks                → lista IDs de marcadores publicados
REM   talos --lojas                    → lista lojas do Qlik
REM   talos --grau                     → mostra qNums de Grau Fidelidade
REM   talos --churn                    → mostra qNums de Churn
REM ─────────────────────────────────────────────────────────────────────────────
REM %~dp0 = pasta deste .bat (portável — funciona em qualquer conta/computador)
cd /d "%~dp0"
python talos_engine_api.py %*
