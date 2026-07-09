# Instalando o Hermes num computador novo

Guia rápido para colocar o Hermes rodando em qualquer computador — sem precisar
de ajuda de TI para os passos de credenciais e conexão (o próprio Hermes pede
o que falta, na tela **Instalação**).

---

## 1. Antes de abrir o Hermes (uma vez por computador)

Instale, na ordem:

1. **Python** — [python.org/downloads](https://www.python.org/downloads/), versão 3.11 ou mais
   recente. Na tela de instalação, **marque a caixa "Add python.exe to PATH"**
   (é isso que faz o atalho `Hermes.vbs` encontrar o Python sozinho).
2. **Google Chrome** — [google.com/chrome](https://www.google.com/chrome/), se ainda não tiver.

## 2. Copiar a pasta do Hermes

Copie a pasta **TALOS** inteira (a mesma que você está lendo este arquivo agora)
para o computador novo — pode ser em qualquer lugar (Desktop, Documentos, etc.).
Não precisa ser no mesmo caminho de outro computador.

## 3. Instalar as dependências do Python

Abra o Prompt de Comando **dentro da pasta TALOS** copiada e rode:

```bat
pip install -r requirements.txt
```

Isso instala tudo que o Hermes precisa (Flet, Playwright, pandas, etc.) — só
precisa fazer isso uma vez por computador.

## 4. Abrir o Hermes

Dê duplo clique em **`Hermes.vbs`** (ou crie um atalho para ele na Área de
Trabalho/Menu Iniciar, para o uso do dia a dia).

Na **primeira vez**, como ainda não há nenhuma credencial configurada nesse
computador, o Hermes abre direto na tela **Instalação** — é o assistente que
substitui qualquer configuração manual.

---

## 5. Assistente de Instalação (dentro do Hermes)

A tela tem três partes:

### 5.1 Credenciais
Preencha pelo menos o **Monday — API Token** (obrigatório — sem ele nada
funciona). Os demais campos (CMS, Qlik, eMercado, Anthropic) são recomendados
ou opcionais — o próprio campo explica para que servem. Clique em
**"Salvar credenciais preenchidas"**. Elas ficam gravadas neste computador
(variável de ambiente do Windows) — não precisa reabrir o Hermes depois de salvar.

> Onde pegar o token do Monday: seu avatar (canto superior direito) →
> **Administração** → **API** → gerar/copiar o token.

### 5.2 Chrome de depuração
Clique em **"Criar/recriar atalho 'Talos.lnk'"** — o Hermes cria um atalho na
Área de Trabalho apontando para um Chrome dedicado (perfil próprio, não é o
Chrome do dia a dia da pessoa). Dê duplo clique nesse atalho e faça login
**uma única vez** no Qlik, no CMS Zeuss e no eMercado, dentro dessa janela do
Chrome. O Hermes reaproveita essa sessão logada daí em diante — não pede login
de novo, a menos que a sessão expire.

### 5.3 Testes de conexão
Use os botões **"Testar Monday"** e **"Testar Qlik"** — o resultado aparece no
console ao lado. Se algum teste falhar, a mensagem de erro explica o motivo.

---

## 6. Pronto

Quando a credencial do Monday estiver salva, o aviso amarelo desaparece e o
Hermes libera as outras telas (Central, Íris, Conversão, etc.) normalmente.
Você pode voltar à tela **Instalação** a qualquer momento pela barra lateral
— por exemplo, para trocar uma senha ou recriar o atalho do Chrome.

---

## Dúvidas comuns

**"O Hermes não abre nada ao dar duplo clique no Hermes.vbs"**
Provavelmente o Python não foi instalado com "Add to PATH" marcado. Reinstale
o Python marcando essa opção, ou abra o `talos-app.bat` (mostra o erro no
Prompt).

**"Testei o Monday e deu erro"**
Confira se colou o token certo (sem espaços em branco) e se ele ainda é
válido no Monday (Administração → API).

**"Testei o Qlik e falhou"**
Confirme que o atalho `Talos.lnk` foi aberto e que você já fez login no Qlik
naquela janela específica do Chrome (não no Chrome normal).

**Cada pessoa precisa repetir tudo isso?**
Sim — cada computador guarda suas próprias credenciais e sua própria sessão
de Chrome. É rápido (uns 5 minutos) e só precisa ser feito uma vez por máquina.
