import json
from datetime import datetime, timezone

from radar import notion, vigia

AGORA = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
EM_DIA = {"cripto": "2026-12-01T13:00:00Z", "acoes": "2026-12-01T13:00:00Z"}


def painel(iso):
    return {"atualizado_em_utc": iso, "ativos": []}


def grava_painel(pasta, iso):
    (pasta / "painel.json").write_text(json.dumps(painel(iso)), encoding="utf-8")


def ids(problemas):
    return [p["id"] for p in problemas]


class NotionFalso:
    def __init__(self, dados=None, erro=None, batimento=None, publicar_ok=True):
        self.dados, self.erro, self.publicar_ok = dados, erro, publicar_ok
        self.batimento = EM_DIA if batimento is None else batimento
        self.publicados = []

    def ler(self):
        return (None, self.erro) if self.erro else (self.dados, None)

    def publicar(self, dados):
        self.publicados.append(dados)
        if self.publicar_ok:
            self.dados, self.erro = dados, None
        return self.publicar_ok

    def batimentos(self):
        return self.batimento, None


def test_tudo_em_dia():
    p = painel("2026-12-01T14:00:00Z")
    assert vigia.checar(AGORA, p, {"atualizado_em_utc": "2026-12-01T14:00:00Z"}, None, EM_DIA) == []


def test_robo_parado_mais_de_12_horas():
    probs = vigia.checar(AGORA, painel("2026-12-01T02:30:00Z"))
    assert ids(probs) == ["robo_parado"]
    assert "30/11/2026 às 23:30" in probs[0]["texto"]  # hora de Brasília
    assert "12,5 horas" in probs[0]["texto"]


def test_sem_painel_e_problema():
    assert ids(vigia.checar(AGORA, None)) == ["robo_parado"]


def test_notion_com_erro_ou_atrasado():
    p = painel("2026-12-01T14:00:00Z")
    assert ids(vigia.checar(AGORA, p, None, "HTTP 401")) == ["notion_erro"]
    assert ids(vigia.checar(AGORA, p, {"atualizado_em_utc": "2026-12-01T12:00:00Z"})) == ["notion_atrasado"]
    assert ids(vigia.checar(AGORA, p, {"aguardando": "x"})) == ["notion_atrasado"]
    assert vigia.checar(AGORA, p, {"atualizado_em_utc": "2026-12-01T12:45:00Z"}) == []


def test_cowork_parado():
    p = painel("2026-12-01T14:00:00Z")
    ok = {"atualizado_em_utc": "2026-12-01T14:00:00Z"}
    velho = {"cripto": "2026-11-30T20:00:00Z", "acoes": "2026-11-28T20:00:00Z"}
    assert ids(vigia.checar(AGORA, p, ok, None, velho)) == ["cowork_cripto"]  # 19 h; ações 67 h ainda ok
    assert ids(vigia.checar(AGORA, p, ok, None, {})) == ["cowork_cripto", "cowork_acoes"]
    assert ids(vigia.checar(AGORA, p, ok, None, None, "sem página")) == ["cowork_sem_batimento"]


def test_corrige_o_notion_sozinho(tmp_path):
    grava_painel(tmp_path, "2026-12-01T14:00:00Z")
    conexao = NotionFalso(dados={"atualizado_em_utc": "2026-12-01T09:00:00Z"})
    enviados = []
    vigia.rodar(AGORA, tmp_path, enviados.append, conexao)
    assert len(conexao.publicados) == 1
    assert len(enviados) == 1 and "CORRIGIDO SOZINHO" in enviados[0] and "PROBLEMA" not in enviados[0]
    assert not (tmp_path / "vigia.json").exists()  # nenhum problema ficou aberto


def test_avisa_quando_a_correcao_falha(tmp_path):
    grava_painel(tmp_path, "2026-12-01T14:00:00Z")
    conexao = NotionFalso(erro="HTTP 401", publicar_ok=False)
    enviados = []
    vigia.rodar(AGORA, tmp_path, enviados.append, conexao)
    assert "PROBLEMA: Não consegui ler a página do Notion" in enviados[0]


def test_avisa_uma_vez_e_avisa_quando_resolve(tmp_path):
    grava_painel(tmp_path, "2026-12-01T01:00:00Z")
    enviados = []

    texto, disparar = vigia.rodar(AGORA, tmp_path, enviados.append)
    assert disparar is True
    assert len(enviados) == 1 and "PROBLEMA" in enviados[0]
    assert enviados[0].endswith("Não é recomendação de investimento.")

    vigia.rodar(AGORA, tmp_path, enviados.append)
    assert len(enviados) == 1  # mesmo problema: não repete

    grava_painel(tmp_path, "2026-12-01T14:30:00Z")
    texto, disparar = vigia.rodar(AGORA, tmp_path, enviados.append)
    assert disparar is False
    assert len(enviados) == 2 and "RESOLVIDO: o robô voltou" in enviados[1]
    assert json.loads((tmp_path / "vigia.json").read_text(encoding="utf-8"))["abertos"] == {}


def test_falha_no_envio_nao_grava_estado(tmp_path):
    grava_painel(tmp_path, "2026-12-01T01:00:00Z")

    def quebra(texto):
        raise RuntimeError("telegram fora")

    try:
        vigia.rodar(AGORA, tmp_path, quebra)
    except RuntimeError:
        pass
    assert not (tmp_path / "vigia.json").exists()


def test_disparar_rodada_extra_depois_de_3_horas(tmp_path):
    grava_painel(tmp_path, "2026-12-01T11:30:00Z")
    assert vigia.rodar(AGORA, tmp_path)[1] is True
    grava_painel(tmp_path, "2026-12-01T12:30:00Z")
    assert vigia.rodar(AGORA, tmp_path)[1] is False


class Resposta:
    def __init__(self, corpo):
        self.status_code, self._corpo = 200, corpo

    def json(self):
        return self._corpo


def test_notion_ler_junta_os_trechos(monkeypatch):
    texto = json.dumps({"atualizado_em_utc": "2026-12-01T14:00:00Z", "x": "é" * 3000})
    trechos = [{"plain_text": texto[i:i + 1900]} for i in range(0, len(texto), 1900)]
    monkeypatch.setattr(notion.requests, "get", lambda url, headers, json, timeout: Resposta(
        {"results": [{"id": "c1", "type": "code", "code": {"rich_text": trechos}}]}))
    assert notion.ler("t", "p")["atualizado_em_utc"] == "2026-12-01T14:00:00Z"


def test_notion_batimentos(monkeypatch):
    def get(url, headers, json, timeout):
        if "/blocks/pag/" in url:
            return Resposta({"results": [{"id": "c1", "type": "code"},
                                         {"id": "sub", "type": "child_page",
                                          "child_page": {"title": notion.TITULO_BATIMENTO}}]})
        return Resposta({"results": [
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "As tarefas escrevem aqui."}]}},
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "cripto: 2026-12-01T13:36:00Z"}]}},
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "acoes: 2026-12-01T13:40:00Z"}]}}]})

    monkeypatch.setattr(notion.requests, "get", get)
    assert notion.batimentos("t", "pag") == {"cripto": "2026-12-01T13:36:00Z", "acoes": "2026-12-01T13:40:00Z"}
