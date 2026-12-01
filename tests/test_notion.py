import json

import pytest
import requests

from radar import notion, rodar


class Resposta:
    def __init__(self, status, corpo):
        self.status_code, self._corpo = status, corpo

    def json(self):
        return self._corpo


def test_partes_respeita_o_limite_do_notion():
    texto = "á" * 4000
    p = notion.partes(texto)
    assert len(p) == 3
    assert all(len(x["text"]["content"]) <= 2000 for x in p)
    assert "".join(x["text"]["content"] for x in p) == texto


def test_partes_grande_demais():
    with pytest.raises(notion.ErroNotion):
        notion.partes("x" * (notion.TAMANHO_PARTE * notion.MAX_PARTES + 1))


def test_publicar_troca_o_bloco_de_codigo(monkeypatch):
    chamadas = []

    def get(url, headers, json, timeout):
        chamadas.append(("GET", url, headers))
        return Resposta(200, {"results": [{"id": "p1", "type": "paragraph"},
                                          {"id": "c1", "type": "code"}]})

    def patch(url, headers, json, timeout):
        chamadas.append(("PATCH", url, json))
        return Resposta(200, {"id": "c1"})

    monkeypatch.setattr(notion.requests, "get", get)
    monkeypatch.setattr(notion.requests, "patch", patch)
    dados = {"atualizado_em_utc": "2026-12-01T12:00:00Z", "ativos": [{"id": "btc", "preco_usd": 1.5}]}
    assert notion.publicar(dados, "segredo", "pag1") == "c1"
    assert chamadas[0][1].endswith("/blocks/pag1/children?page_size=100")
    assert chamadas[0][2]["Authorization"] == "Bearer segredo"
    corpo = chamadas[1][2]["code"]
    assert corpo["language"] == "json"
    assert json.loads("".join(t["text"]["content"] for t in corpo["rich_text"])) == dados


def test_pagina_sem_bloco_de_codigo(monkeypatch):
    monkeypatch.setattr(notion.requests, "get",
                        lambda url, headers, json, timeout: Resposta(200, {"results": []}))
    with pytest.raises(notion.ErroNotion, match="bloco de código"):
        notion.publicar({}, "segredo", "pag1")


def test_erro_nao_mostra_o_token(monkeypatch):
    monkeypatch.setattr(notion.requests, "get",
                        lambda url, headers, json, timeout: Resposta(401, {"code": "unauthorized",
                                                                           "message": "API token is invalid."}))
    with pytest.raises(notion.ErroNotion) as erro:
        notion.publicar({}, "segredo-123", "pag1")
    assert "segredo-123" not in str(erro.value)
    assert "401" in str(erro.value)

    def falha(url, headers, json, timeout):
        raise requests.ConnectionError(f"erro em {url} com {headers}")

    monkeypatch.setattr(notion.requests, "get", falha)
    with pytest.raises(notion.ErroNotion) as erro:
        notion.publicar({}, "segredo-123", "pag1")
    assert "segredo-123" not in str(erro.value)


def test_credenciais(monkeypatch):
    monkeypatch.setattr(notion, "carregar_env", lambda: None)
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.delenv("NOTION_PAGE_ID", raising=False)
    assert notion.credenciais() is None
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("NOTION_PAGE_ID", "4294610c-c51e-81b8-981e-fd7807e766ad")
    assert notion.credenciais() == ("t", "4294610cc51e81b8981efd7807e766ad")


def test_falha_no_notion_nao_derruba_a_rodada(monkeypatch):
    def quebra(dados, token, pagina):
        raise notion.ErroNotion("fora do ar")

    monkeypatch.setattr(notion, "publicar", quebra)
    assert rodar.publicar_no_notion({}, cred=("t", "p")) == "falhou"
    monkeypatch.setattr(notion, "credenciais", lambda: None)
    assert rodar.publicar_no_notion({}).startswith("não configurado")
