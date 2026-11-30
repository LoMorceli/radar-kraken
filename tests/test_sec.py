import json
from datetime import datetime, timezone

import pytest

from radar import sec

AGORA = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)

CONFIG = {
    "compra_minima_usd": 1000000,
    "empresas": {"nvda": {"cik": 1045810, "nome": "NVIDIA", "ticker": "NVDA"}},
    "fundos": [{"cik": 1067983, "nome": "Berkshire Hathaway"}],
    "cusips": {"67066G104": "nvda", "037833100": "aapl", "78462F103": "spx"},
}


def _envios(lista):
    return json.dumps({"filings": {"recent": {
        "form": [e[0] for e in lista], "accessionNumber": [e[1] for e in lista],
        "filingDate": [e[2] for e in lista], "reportDate": [e[3] for e in lista],
        "primaryDocument": [e[4] for e in lista]}}})


def _form4(codigo="P", acoes=10000, preco=150.0, diretor=True, titulo=""):
    officer = f"<isOfficer>1</isOfficer><officerTitle>{titulo}</officerTitle>" if titulo else ""
    return f"""<?xml version="1.0"?>
<ownershipDocument>
 <reportingOwner>
  <reportingOwnerId><rptOwnerName>Fulano de Tal</rptOwnerName></reportingOwnerId>
  <reportingOwnerRelationship>{'<isDirector>1</isDirector>' if diretor else ''}{officer}</reportingOwnerRelationship>
 </reportingOwner>
 <nonDerivativeTable>
  <nonDerivativeTransaction>
   <transactionDate><value>2026-11-26</value></transactionDate>
   <transactionCoding><transactionCode>{codigo}</transactionCode></transactionCoding>
   <transactionAmounts>
    <transactionShares><value>{acoes}</value></transactionShares>
    <transactionPricePerShare><value>{preco}</value></transactionPricePerShare>
    <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
   </transactionAmounts>
  </nonDerivativeTransaction>
 </nonDerivativeTable>
</ownershipDocument>"""


def _tabela(linhas):
    corpo = "".join(
        f"<infoTable><nameOfIssuer>X</nameOfIssuer><cusip>{c}</cusip><value>{v}</value>"
        f"<shrsOrPrnAmt><sshPrnamt>{a}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>"
        f"{f'<putCall>{pc}</putCall>' if pc else ''}</infoTable>"
        for c, v, a, pc in linhas)
    return f'<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">{corpo}</informationTable>'


@pytest.fixture
def sec_falsa(monkeypatch):
    paginas = {}
    pedidos = []

    def falso(url):
        pedidos.append(url)
        if url not in paginas:
            raise AssertionError(f"endereço inesperado: {url}")
        return paginas[url]

    monkeypatch.setattr(sec, "_baixar", falso)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    base = "https://www.sec.gov/Archives/edgar/data/"
    paginas["https://data.sec.gov/submissions/CIK0001045810.json"] = _envios([
        ("4", "0001-26-000003", "2026-11-28", "", "xslF345X05/compra.xml"),
        ("4", "0001-26-000002", "2026-11-28", "", "xslF345X05/venda.xml"),
        ("4", "0001-26-000001", "2026-10-01", "", "xslF345X05/antiga.xml"),
        ("10-Q", "0001-26-000000", "2026-11-20", "2026-10-31", "relatorio.htm"),
    ])
    paginas[base + "1045810/000126000003/compra.xml"] = _form4(acoes=10000, preco=150.0, titulo="CFO")
    paginas[base + "1045810/000126000002/venda.xml"] = _form4(codigo="S")
    paginas["https://data.sec.gov/submissions/CIK0001067983.json"] = _envios([
        ("13F-HR", "0002-26-000002", "2026-11-14", "2026-09-30", "primary_doc.xml"),
        ("13F-HR", "0002-26-000001", "2026-08-14", "2026-06-30", "primary_doc.xml"),
    ])
    for acesso in ("000226000002", "000226000001"):
        paginas[base + f"1067983/{acesso}/index.json"] = json.dumps({"directory": {"item": [
            {"name": "primary_doc.xml"}, {"name": "tabela.xml"}]}})
    paginas[base + "1067983/000226000002/tabela.xml"] = _tabela([
        ("037833100", 50000000000, 200000000, ""), ("67066G104", 900000000, 5000000, ""),
        ("78462F103", 1000, 10, "Put"), ("999999999", 1, 1, "")])
    paginas[base + "1067983/000226000001/tabela.xml"] = _tabela([
        ("037833100", 60000000000, 250000000, ""), ("78462F103", 70000000, 100000, "")])
    return paginas, pedidos


def test_le_compra_do_form4():
    f4 = sec.ler_form4(_form4(acoes=1000, preco=20.5, titulo="CFO"))
    assert f4["nome"] == "Fulano de Tal"
    assert f4["cargos"] == ["membro do conselho", "executivo (CFO)"]
    assert f4["compras"] == [{"data": "2026-11-26", "acoes": 1000.0, "preco": 20.5}]


def test_venda_nao_e_compra():
    assert sec.ler_form4(_form4(codigo="S"))["compras"] == []


def test_avisa_so_compra_grande_e_recente(sec_falsa):
    mensagens, novos = sec.checar_form4(CONFIG, {}, AGORA.date())
    assert novos == ["0001-26-000003", "0001-26-000002"]  # a de outubro é antiga demais
    assert len(mensagens) == 1  # a venda não vira aviso
    m = mensagens[0]
    assert m.startswith("Compra de diretor: NVIDIA (NVDA). Fulano de Tal, membro do conselho, executivo (CFO)")
    assert "10.000 ações a US$ 150,00 em média, total de US$ 1.500.000,00, em 26/11/2026" in m
    assert "entregue à SEC em 28/11/2026" in m
    assert m.endswith("Não é recomendação de investimento.")


def test_compra_pequena_nao_avisa(sec_falsa):
    paginas, _ = sec_falsa
    paginas["https://www.sec.gov/Archives/edgar/data/1045810/000126000003/compra.xml"] = _form4(acoes=100, preco=150)
    mensagens, _ = sec.checar_form4(CONFIG, {}, AGORA.date())
    assert mensagens == []


def test_form4_ja_visto_nao_e_baixado_de_novo(sec_falsa):
    _, pedidos = sec_falsa
    estado = {"form4_vistos": ["0001-26-000003", "0001-26-000002"]}
    mensagens, novos = sec.checar_form4(CONFIG, estado, AGORA.date())
    assert mensagens == [] and novos == []
    assert pedidos == ["https://data.sec.gov/submissions/CIK0001045810.json"]


def test_le_13f_soma_e_ignora_opcoes():
    pos = sec.ler_13f(_tabela([("67066G104", 100, 10, ""), ("67066G104", 50, 5, ""),
                               ("67066G104", 999, 99, "Call")]), CONFIG["cusips"])
    assert pos == {"nvda": {"acoes": 15.0, "valor_usd": 150.0}}


def test_13f_novo_compara_com_o_anterior(sec_falsa):
    mensagens, guardado = sec.checar_13f(CONFIG, {})
    assert guardado == {"1067983": "0002-26-000002"}
    m = mensagens[0]
    assert m.startswith("Carteira mais recente (começando a acompanhar): Berkshire Hathaway "
                        "(Formulário 13F com posição em 30/09/2026, "
                        "entregue à SEC em 14/11/2026, comparando com o trimestre anterior).")
    assert "- AAPL: 200.000.000 ações, US$ 50.000.000.000,00 (-20,0% de ações)" in m
    assert "- NVDA: 5.000.000 ações, US$ 900.000.000,00 (posição nova)" in m
    assert "- SPY (ETF do S&P 500): nenhuma ação (vendeu tudo; tinha 100.000 ações)" in m
    assert m.endswith("Não é recomendação de investimento.")


def test_13f_seguinte_e_carteira_nova(sec_falsa):
    mensagens, _ = sec.checar_13f(CONFIG, {"13f": {"1067983": "0002-26-000001"}})
    assert mensagens[0].startswith("Carteira nova: Berkshire Hathaway")


def test_13f_nt_mais_novo_nao_mostra_carteira_velha(sec_falsa, capsys):
    paginas, _ = sec_falsa
    paginas["https://data.sec.gov/submissions/CIK0001067983.json"] = _envios([
        ("13F-NT", "0002-26-000003", "2026-11-16", "2026-09-30", "primary_doc.xml"),
        ("13F-HR", "0002-26-000002", "2026-05-15", "2026-03-31", "primary_doc.xml"),
    ])
    mensagens, guardado = sec.checar_13f(CONFIG, {})
    assert mensagens == [] and guardado == {}
    assert "13F-NT" in capsys.readouterr().err


def test_13f_ja_avisado_nao_repete(sec_falsa):
    mensagens, _ = sec.checar_13f(CONFIG, {"13f": {"1067983": "0002-26-000002"}})
    assert mensagens == []


def test_rodada_grava_estado_so_com_telegram(sec_falsa, tmp_path):
    enviados = []
    sec.rodar(AGORA, tmp_path, enviar_fn=enviados.append, config=CONFIG)
    assert len(enviados) == 2  # 1 compra de diretor + 1 carteira nova
    estado = json.loads((tmp_path / "sec_estado.json").read_text(encoding="utf-8"))
    assert estado["13f"] == {"1067983": "0002-26-000002"}
    assert "0001-26-000003" in estado["form4_vistos"]
    # na rodada seguinte, nada de novo
    enviados.clear()
    sec.rodar(AGORA, tmp_path, enviar_fn=enviados.append, config=CONFIG)
    assert enviados == []


def test_sem_telegram_so_mostra(sec_falsa, tmp_path):
    mensagens = sec.rodar(AGORA, tmp_path, enviar_fn=None, config=CONFIG)
    assert len(mensagens) == 2 and not (tmp_path / "sec_estado.json").exists()


def test_sem_user_agent_da_erro_claro(monkeypatch):
    monkeypatch.setattr(sec.telegram, "carregar_env", lambda: None)
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(sec.ErroSec, match="SEC_USER_AGENT"):
        sec.user_agent()


def test_config_de_verdade():
    config = sec.carregar_config()
    assert len(config["empresas"]) == 8 and len(config["fundos"]) == 3
    assert config["cusips"]["023135106"] == "amzn"  # CUSIP com zero na frente continua texto
    texto = sec.ARQUIVO_CONFIG.read_text(encoding="utf-8").lower()
    assert "@" not in texto and "lorenzo" not in texto
