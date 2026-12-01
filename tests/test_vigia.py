import json
from datetime import datetime, timezone

from radar import notion, vigia

AGORA = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


def painel(iso):
    return {"atualizado_em_utc": iso, "ativos": []}


def grava_painel(pasta, iso):
    (pasta / "painel.json").write_text(json.dumps(painel(iso)), encoding="utf-8")


def ids(problemas):
    return [p["id"] for p in problemas]


def test_tudo_em_dia():
    p = painel("2026-12-01T14:00:00Z")
    assert vigia.checar(AGORA, p, {"atualizado_em_utc": "2026-12-01T14:00:00Z"}) == []


def test_robo_parado_mais_de_12_horas():
    probs = vigia.checar(AGORA, painel("2026-12-01T02:30:00Z"))
    assert ids(probs) == ["robo_parado"]
    assert "01/12/2026 às 23:30" not in probs[0]["texto"]  # hora de Brasília, não UTC
    assert "30/11/2026 às 23:30" in probs[0]["texto"]
    assert "12,5 horas" in probs[0]["texto"]


def test_sem_painel_e_problema():
    assert ids(vigia.checar(AGORA, None)) == ["robo_parado"]


def test_notion_com_erro_ou_atrasado():
    p = painel("2026-12-01T14:00:00Z")
    assert ids(vigia.checar(AGORA, p, None, "HTTP 401")) == ["notion_erro"]
    assert ids(vigia.checar(AGORA, p, {"atualizado_em_utc": "2026-12-01T12:00:00Z"})) == ["notion_atrasado"]
    assert ids(vigia.checar(AGORA, p, {"aguardando": "x"})) == ["notion_atrasado"]
    # até 90 minutos de diferença é normal
    assert vigia.checar(AGORA, p, {"atualizado_em_utc": "2026-12-01T12:45:00Z"}) == []


def test_ponte_nao_configurada_nao_e_problema():
    assert vigia.checar(AGORA, painel("2026-12-01T14:00:00Z"), None, None) == []


def test_avisa_uma_vez_e_avisa_quando_resolve(tmp_path):
    grava_painel(tmp_path, "2026-12-01T01:00:00Z")
    enviados = []
    sem_notion = lambda: (None, None)

    texto, disparar = vigia.rodar(AGORA, tmp_path, enviados.append, sem_notion)
    assert disparar is True
    assert len(enviados) == 1 and "PROBLEMA" in enviados[0]
    assert enviados[0].endswith("Não é recomendação de investimento.")

    vigia.rodar(AGORA, tmp_path, enviados.append, sem_notion)
    assert len(enviados) == 1  # mesmo problema: não repete

    grava_painel(tmp_path, "2026-12-01T14:30:00Z")
    texto, disparar = vigia.rodar(AGORA, tmp_path, enviados.append, sem_notion)
    assert disparar is False
    assert len(enviados) == 2 and "RESOLVIDO: o robô voltou" in enviados[1]
    assert json.loads((tmp_path / "vigia.json").read_text(encoding="utf-8"))["abertos"] == {}


def test_falha_no_envio_nao_grava_estado(tmp_path):
    grava_painel(tmp_path, "2026-12-01T01:00:00Z")

    def quebra(texto):
        raise RuntimeError("telegram fora")

    try:
        vigia.rodar(AGORA, tmp_path, quebra, lambda: (None, None))
    except RuntimeError:
        pass
    assert not (tmp_path / "vigia.json").exists()  # o aviso sai na próxima vez


def test_disparar_rodada_extra_depois_de_3_horas(tmp_path):
    grava_painel(tmp_path, "2026-12-01T11:30:00Z")
    _, disparar = vigia.rodar(AGORA, tmp_path, None, lambda: (None, None))
    assert disparar is True
    grava_painel(tmp_path, "2026-12-01T12:30:00Z")
    _, disparar = vigia.rodar(AGORA, tmp_path, None, lambda: (None, None))
    assert disparar is False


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
