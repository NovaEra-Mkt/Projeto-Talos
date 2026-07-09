#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════╗
║   TALOS — Teste isolado do seletor MuiGrid-direction-xs-column  ║
║   Objetivo: validar se o h6 dos filtros é encontrado e clicável ║
║   sem tocar no Monday nem processar nenhuma campanha real.      ║
╚══════════════════════════════════════════════════════════════════╝

USO:
    python testar_seletor_qlik.py

PRÉ-REQUISITO:
    Chrome aberto com:
    "C:\Program Files\Google\Chrome\Application\chrome.exe"
        --remote-debugging-port=9222
        --user-data-dir="C:/ChromeDebug"
"""

import time
import sys
import logging

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# ─── Logging ────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("teste_seletor")

# ─── Config ──────────────────────────────────────────────────────────────────
QLIK_URL = (
    "https://qlik.zeussapp.com.br/sense/app/"
    "2955a8ac-b271-49d3-bc09-bf3470f59709/sheet/"
    "bf453004-0e5e-44c6-a872-7e36efd97f4b/state/analysis"
)

# Filtros que queremos testar (na ordem em que aparecem na tela)
FILTROS_PARA_TESTAR = [
    "Cliente Cadastrado",
    "Rede Preferida",
    "Mês Ano",
]


# ─── Conectar ao Chrome já aberto ─────────────────────────────────────────────
def conectar_chrome(porta: int = 9222) -> webdriver.Chrome:
    opts = Options()
    opts.add_experimental_option("debuggerAddress", f"127.0.0.1:{porta}")
    try:
        driver = webdriver.Chrome(options=opts)
        log.info(f"✅ Conectado ao Chrome na porta {porta}")
        log.info(f"   Aba atual: {driver.title} — {driver.current_url[:60]}...")
        return driver
    except Exception as e:
        log.error(f"❌ Não foi possível conectar ao Chrome na porta {porta}.")
        log.error("   Abra o Chrome com --remote-debugging-port=9222 e tente novamente.")
        log.error(f"   Detalhe: {e}")
        sys.exit(1)


# ─── Aguardar página Qlik carregar ────────────────────────────────────────────
def aguardar_qlik(driver, timeout: int = 30) -> bool:
    log.info("⏳ Aguardando a página do Qlik carregar (detectando h6 dos filtros)...")
    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((
                By.XPATH,
                "//div[contains(@class,'MuiGrid-direction-xs-column')]//h6"
            ))
        )
        log.info("✅ Página carregada — filtros detectados via MuiGrid-direction-xs-column")
        return True
    except Exception:
        log.error("❌ Tempo esgotado — não encontrou nenhum h6 dentro de MuiGrid-direction-xs-column")
        log.error("   Verifique se a URL do Qlik está aberta e logada.")
        return False


# ─── Listar todos os filtros encontrados ──────────────────────────────────────
def listar_filtros(driver):
    elementos = driver.find_elements(
        By.XPATH,
        "//div[contains(@class,'MuiGrid-direction-xs-column')]//h6"
    )
    if not elementos:
        log.warning("⚠️  Nenhum h6 encontrado dentro de MuiGrid-direction-xs-column")
        return []

    nomes = []
    log.info(f"📋 {len(elementos)} filtro(s) encontrado(s):")
    for i, el in enumerate(elementos, 1):
        texto = el.text.strip()
        nomes.append(texto)
        log.info(f"   {i:02d}. '{texto}'")
    return nomes


# ─── Testar abertura de um filtro ─────────────────────────────────────────────
def testar_abrir_filtro(driver, nome_filtro: str) -> dict:
    resultado = {"filtro": nome_filtro, "encontrado": False, "pai_encontrado": False, "clique_ok": False}

    log.info(f"\n{'─'*55}")
    log.info(f"🔬 Testando filtro: '{nome_filtro}'")

    # Passo 1: localizar o h6
    try:
        titulo = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((
                By.XPATH,
                f"//h6[normalize-space(text())='{nome_filtro}']"
            ))
        )
        resultado["encontrado"] = True
        log.info(f"   ✅ h6 encontrado — texto: '{titulo.text.strip()}'")
    except Exception as e:
        log.error(f"   ❌ h6 NÃO encontrado: {e}")
        return resultado

    # Passo 2: scroll para centralizar
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", titulo)
    time.sleep(0.5)

    # Passo 3: subir para o container pai .MuiGrid-direction-xs-column
    pai = driver.execute_script(
        "return arguments[0].closest('.MuiGrid-direction-xs-column');", titulo
    )
    if pai:
        resultado["pai_encontrado"] = True
        log.info("   ✅ Container pai (.MuiGrid-direction-xs-column) encontrado via JS")
    else:
        log.warning("   ⚠️  Container pai NÃO encontrado — usará clique direto no h6")

    # Passo 4: clicar (no pai ou no h6)
    alvo = pai if pai else titulo
    try:
        driver.execute_script("arguments[0].click();", alvo)
        resultado["clique_ok"] = True
        log.info("   ✅ Clique via JavaScript executado")
    except Exception as e:
        log.error(f"   ❌ Falha no clique: {e}")
        return resultado

    # Passo 5: aguardar 3s e verificar se caixa de pesquisa apareceu
    time.sleep(3)
    try:
        input_pesquisa = driver.find_element(By.CSS_SELECTOR, "input.lui-search__input")
        log.info("   🎉 SUCESSO — caixa de pesquisa (lui-search__input) apareceu após clique!")
        resultado["painel_abriu"] = True
    except Exception:
        log.warning("   ⚠️  Caixa de pesquisa não apareceu — painel pode não ter aberto")
        resultado["painel_abriu"] = False

        # Diagnóstico adicional: capturar HTML ao redor do h6
        try:
            html_vizinho = driver.execute_script(
                "return arguments[0].parentElement.outerHTML.substring(0,500);", titulo
            )
            log.info(f"   📄 HTML do pai do h6 (primeiros 500 chars):\n{html_vizinho}")
        except Exception:
            pass

    # Fechar com ESC para não deixar painel aberto
    try:
        driver.find_element(By.TAG_NAME, "body").send_keys("\x1b")  # ESC
        time.sleep(0.5)
    except Exception:
        pass

    return resultado


# ─── Relatório final ──────────────────────────────────────────────────────────
def imprimir_relatorio(resultados: list):
    log.info(f"\n{'═'*55}")
    log.info("📊 RELATÓRIO FINAL")
    log.info(f"{'═'*55}")
    for r in resultados:
        status = "✅ OK" if r.get("painel_abriu") else ("⚠️  SEM PAINEL" if r.get("clique_ok") else "❌ FALHOU")
        log.info(f"  {status}  —  '{r['filtro']}'")
    log.info(f"{'═'*55}\n")


# ─── Main ─────────────────────────────────────────────────────────────────────
def main():
    log.info("🐾 Hipátia iniciando teste do seletor MuiGrid-direction-xs-column...")
    log.info(f"   URL alvo: {QLIK_URL[:60]}...")

    driver = conectar_chrome(porta=9222)

    # Navegar para o Qlik (ou só verificar se já está lá)
    if "qlik.zeussapp" not in driver.current_url:
        log.info("📌 Navegando para o Qlik Sense...")
        driver.get(QLIK_URL)
        time.sleep(5)

    if not aguardar_qlik(driver, timeout=30):
        log.error("Abortando — página não carregou.")
        sys.exit(1)

    # Listar todos os filtros visíveis
    filtros_na_tela = listar_filtros(driver)

    # Testar os filtros-alvo
    resultados = []
    for nome in FILTROS_PARA_TESTAR:
        if nome not in filtros_na_tela:
            log.warning(f"⚠️  '{nome}' não está na lista de filtros visíveis — pulando")
            resultados.append({"filtro": nome, "encontrado": False,
                                "pai_encontrado": False, "clique_ok": False, "painel_abriu": False})
            continue
        resultado = testar_abrir_filtro(driver, nome)
        resultados.append(resultado)
        time.sleep(1)

    imprimir_relatorio(resultados)


if __name__ == "__main__":
    main()
