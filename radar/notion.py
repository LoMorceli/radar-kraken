"""Ponte com o Notion: copia o painel.json para um bloco de código de uma página do Notion.

O painel "Radar de Investimentos (Kraken)" do claude.ai não pode ler arquivos de outros sites,
mas pode consultar o Notion pelo conector do Lorenzo toda vez que é aberto. Por isso o robô,
a cada rodada, grava os preços nessa página, e o painel lê de lá.

Configuração (só no GitHub Secrets ou no .env local, nunca no código):
    NOTION_TOKEN    código da integração interna criada em notion.so/profile/integrations
    NOTION_PAGE_ID  id da página "Radar Kraken: preços para o painel" (a integração precisa
                    ter acesso a ela: ... > Conexões > adicionar a integração)

O token é uma senha: ele nunca aparece em mensagens de erro nem na tela.
"""
import json
import os

import requests

from radar.telegram import carregar_env

API = "https://api.notion.com/v1"
VERSAO = "2022-06-28"
TAMANHO_PARTE = 1900  # o Notion aceita até 2000 caracteres por trecho de texto
MAX_PARTES = 100      # e até 100 trechos por bloco


class ErroNotion(Exception):
    pass


def credenciais():
    """(token, page_id), ou None se não estiverem configurados."""
    carregar_env()
    token, pagina = os.environ.get("NOTION_TOKEN"), os.environ.get("NOTION_PAGE_ID")
    return (token, pagina.strip().replace("-", "")) if token and pagina else None


def texto_compacto(dados):
    return json.dumps(dados, ensure_ascii=False, separators=(",", ":"))


def partes(texto, tamanho=TAMANHO_PARTE):
    """Divide o texto em trechos que o Notion aceita, no formato rich_text."""
    pedacos = [texto[i:i + tamanho] for i in range(0, len(texto), tamanho)] or [""]
    if len(pedacos) > MAX_PARTES:
        raise ErroNotion(f"painel grande demais para um bloco do Notion ({len(texto)} caracteres)")
    return [{"type": "text", "text": {"content": p}} for p in pedacos]


def _cabecalhos(token):
    return {"Authorization": f"Bearer {token}", "Notion-Version": VERSAO,
            "Content-Type": "application/json"}


def _pedir(metodo, url, token, corpo=None, timeout=20):
    try:
        r = metodo(url, headers=_cabecalhos(token), json=corpo, timeout=timeout)
    except requests.RequestException as erro:
        raise ErroNotion(f"falha de conexão com o Notion ({type(erro).__name__})") from None
    try:
        dados = r.json()
    except ValueError:
        dados = {}
    if r.status_code != 200:
        raise ErroNotion(f"o Notion recusou o pedido (HTTP {r.status_code}: "
                         f"{dados.get('code', '')} {dados.get('message', 'sem descrição')})".strip())
    return dados


def bloco_de_codigo(token, pagina):
    """Id do primeiro bloco de código da página."""
    dados = _pedir(requests.get, f"{API}/blocks/{pagina}/children?page_size=100", token)
    for bloco in dados.get("results", []):
        if bloco.get("type") == "code":
            return bloco["id"]
    raise ErroNotion("a página do Notion não tem bloco de código para receber os preços")


def ler(token, pagina):
    """Lê de volta o JSON que está no bloco de código da página (usado pelo vigia)."""
    dados = _pedir(requests.get, f"{API}/blocks/{pagina}/children?page_size=100", token)
    for bloco in dados.get("results", []):
        if bloco.get("type") == "code":
            texto = "".join(t.get("plain_text") or t.get("text", {}).get("content", "")
                            for t in bloco["code"].get("rich_text", []))
            try:
                return json.loads(texto)
            except ValueError:
                raise ErroNotion("o bloco de código da página do Notion não tem um JSON válido") from None
    raise ErroNotion("a página do Notion não tem bloco de código para receber os preços")


TITULO_BATIMENTO = "Batimento das tarefas do Cowork"


def batimentos(token, pagina):
    """Lê a subpágina "Batimento das tarefas do Cowork": {"cripto": "2026-...Z", "acoes": "..."}.
    As tarefas do Cowork escrevem ali a hora da última rodada que terminou bem."""
    filhos = _pedir(requests.get, f"{API}/blocks/{pagina}/children?page_size=100", token)
    sub = next((b["id"] for b in filhos.get("results", []) if b.get("type") == "child_page"
                and b["child_page"].get("title") == TITULO_BATIMENTO), None)
    if not sub:
        raise ErroNotion(f"não achei a subpágina \"{TITULO_BATIMENTO}\" no Notion")
    blocos = _pedir(requests.get, f"{API}/blocks/{sub}/children?page_size=100", token)
    achados = {}
    for b in blocos.get("results", []):
        conteudo = b.get(b.get("type"), {})
        texto = "".join(t.get("plain_text", "") for t in conteudo.get("rich_text", []) or [])
        for nome in ("cripto", "acoes"):
            if texto.strip().lower().startswith(nome + ":"):
                achados[nome] = texto.split(":", 1)[1].strip()
    return achados


def publicar(dados, token, pagina):
    """Troca o conteúdo do bloco de código da página pelo painel.json compacto."""
    bloco = bloco_de_codigo(token, pagina)
    corpo = {"code": {"language": "json", "rich_text": partes(texto_compacto(dados))}}
    _pedir(requests.patch, f"{API}/blocks/{bloco}", token, corpo)
    return bloco
