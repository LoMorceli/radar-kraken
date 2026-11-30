"""Etapa 7: o que os grandes investidores estão fazendo, com os dados públicos da SEC.

- Formulário 4: diretores e executivos comprando ações da própria empresa (8 empresas da lista).
  Avisa só compras no mercado (código "P") de pelo menos `compra_minima_usd` (config/sec.yaml).
- Formulário 13F: carteira dos fundos escolhidos (sai a cada 3 meses). Quando sai um 13F novo,
  avisa o que o fundo tem das 8 empresas e dos ETFs, comparando com o trimestre anterior.

A SEC exige um "User-Agent" com nome e e-mail de contato. Ele vem da variável SEC_USER_AGENT
(no GitHub, de um segredo; no computador, do arquivo .env) e nunca fica no código.

    python -m radar.sec     # roda uma vez (sem Telegram configurado, só mostra na tela)
"""
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

from radar import telegram
from radar.coletar import PASTA_DADOS, iso
from radar.formato import num, usd

ARQUIVO_CONFIG = Path(__file__).resolve().parent.parent / "config" / "sec.yaml"
ARQUIVO_ESTADO = "sec_estado.json"
DIAS_PARA_TRAS = 7  # Formulários 4 entregues nos últimos 7 dias (na 1ª vez: 3 dias)
PAUSA = 0.2  # a SEC aceita até 10 consultas por segundo; ficamos bem abaixo
FINAL = "Não é recomendação de investimento."
CARGOS = {"isDirector": "membro do conselho", "isOfficer": "executivo", "isTenPercentOwner": "dono de mais de 10%"}


class ErroSec(Exception):
    pass


# ---------- acesso à SEC ----------

def user_agent():
    telegram.carregar_env()
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua:
        raise ErroSec("falta a variável SEC_USER_AGENT (nome e e-mail de contato que a SEC exige)")
    return ua


def _baixar(url):
    """Baixa um endereço da SEC e devolve o texto. Separado para os testes trocarem por arquivos."""
    ultimo = None
    for tentativa in range(3):
        try:
            r = requests.get(url, headers={"User-Agent": user_agent()}, timeout=20)
            if r.status_code in (429, 500, 502, 503):
                ultimo = f"HTTP {r.status_code}"
            else:
                r.raise_for_status()
                return r.text
        except requests.RequestException as erro:
            ultimo = type(erro).__name__  # sem a URL inteira e sem o cabeçalho
        time.sleep(2 * (tentativa + 1))
    raise ErroSec(f"não consegui baixar {url.split('?')[0]} ({ultimo})")


def baixar(url):
    texto = _baixar(url)
    time.sleep(PAUSA)
    return texto


def envios(cik):
    """Lista dos envios recentes de uma empresa ou fundo: [{form, acesso, data, data_ref, doc}], do mais novo."""
    dados = json.loads(baixar(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"))
    rec = dados["filings"]["recent"]
    return [{"form": rec["form"][i], "acesso": rec["accessionNumber"][i], "data": rec["filingDate"][i],
             "data_ref": rec.get("reportDate", [""] * len(rec["form"]))[i],
             "doc": rec["primaryDocument"][i]} for i in range(len(rec["form"]))]


def pasta_envio(cik, acesso):
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acesso.replace('-', '')}/"


# ---------- Formulário 4 ----------

def _texto(no, caminho):
    achado = no.find(caminho)
    return achado.text.strip() if achado is not None and achado.text else ""


def ler_form4(xml_texto):
    """Lê um Formulário 4: quem é, o cargo e as compras no mercado (código P)."""
    raiz = ET.fromstring(xml_texto)
    dono = raiz.find("reportingOwner")
    rel = dono.find("reportingOwnerRelationship") if dono is not None else None
    cargos = []
    if rel is not None:
        for campo, nome in CARGOS.items():
            if _texto(rel, campo).lower() in ("1", "true"):
                titulo = _texto(rel, "officerTitle") if campo == "isOfficer" else ""
                cargos.append(f"{nome} ({titulo})" if titulo else nome)
    compras = []
    for t in raiz.findall("nonDerivativeTable/nonDerivativeTransaction"):
        if _texto(t, "transactionCoding/transactionCode") != "P":
            continue
        if _texto(t, "transactionAmounts/transactionAcquiredDisposedCode/value") != "A":
            continue
        acoes = float(_texto(t, "transactionAmounts/transactionShares/value") or 0)
        preco = float(_texto(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        compras.append({"data": _texto(t, "transactionDate/value"), "acoes": acoes, "preco": preco})
    return {"nome": _texto(dono, "reportingOwnerId/rptOwnerName") if dono is not None else "",
            "cargos": cargos, "compras": compras}


def _xml_do_form4(doc):
    """O 'primaryDocument' aponta para a versão formatada (xslF345X05/arquivo.xml); o XML puro é o arquivo."""
    return doc.split("/")[-1]


def mensagem_form4(empresa, f4, envio, url):
    total = sum(c["acoes"] * c["preco"] for c in f4["compras"])
    acoes = sum(c["acoes"] for c in f4["compras"])
    medio = total / acoes if acoes else 0
    datas = sorted({c["data"] for c in f4["compras"] if c["data"]})
    quando = " a ".join(date.fromisoformat(d).strftime("%d/%m/%Y") for d in (datas[0], datas[-1])) \
        if datas and datas[0] != datas[-1] else (date.fromisoformat(datas[0]).strftime("%d/%m/%Y") if datas else "?")
    cargo = ", ".join(f4["cargos"]) or "pessoa de dentro da empresa"
    entregue = date.fromisoformat(envio["data"]).strftime("%d/%m/%Y")
    return (f"Compra de diretor: {empresa['nome']} ({empresa['ticker']}). {f4['nome']}, {cargo}, comprou "
            f"{num(acoes, 0)} ações a {usd(medio)} em média, total de {usd(total)}, em {quando} "
            f"(Formulário 4 entregue à SEC em {entregue}). Fonte: {url} . "
            f"Quem é de dentro só compra com o próprio dinheiro quando acredita na empresa, mas isso não garante "
            f"nada sobre o preço. {FINAL}")


def checar_form4(config, estado, hoje):
    """Devolve (mensagens, novos acessos vistos)."""
    vistos = set(estado.get("form4_vistos", []))
    desde = hoje - timedelta(days=DIAS_PARA_TRAS if vistos else 3)
    mensagens, novos = [], []
    for empresa in config["empresas"].values():
        for e in envios(empresa["cik"]):
            if e["form"] != "4" or e["acesso"] in vistos or date.fromisoformat(e["data"]) < desde:
                continue
            novos.append(e["acesso"])
            url = pasta_envio(empresa["cik"], e["acesso"])
            f4 = ler_form4(baixar(url + _xml_do_form4(e["doc"])))
            total = sum(c["acoes"] * c["preco"] for c in f4["compras"])
            if f4["compras"] and total >= float(config["compra_minima_usd"]):
                mensagens.append(mensagem_form4(empresa, f4, e, url))
    return mensagens, novos


# ---------- Formulário 13F ----------

def _sem_namespace(raiz):
    for no in raiz.iter():
        if "}" in no.tag:
            no.tag = no.tag.split("}", 1)[1]
    return raiz


def ler_13f(xml_texto, cusips):
    """Soma, por ativo da lista, ações e valor (US$) da tabela do 13F. Ignora opções (put/call)."""
    raiz = _sem_namespace(ET.fromstring(xml_texto))
    posicoes = {}
    for linha in raiz.findall("infoTable"):
        id_ = cusips.get(_texto(linha, "cusip").upper())
        if not id_ or _texto(linha, "putCall"):
            continue
        p = posicoes.setdefault(id_, {"acoes": 0.0, "valor_usd": 0.0})
        p["acoes"] += float(_texto(linha, "shrsOrPrnAmt/sshPrnamt") or 0)
        p["valor_usd"] += float(_texto(linha, "value") or 0)
    return posicoes


def tabela_do_13f(cik, acesso):
    """Acha, dentro do envio, o arquivo XML com a tabela de posições e devolve o texto dele."""
    pasta = pasta_envio(cik, acesso)
    itens = json.loads(baixar(pasta + "index.json"))["directory"]["item"]
    xmls = [i["name"] for i in itens if i["name"].lower().endswith(".xml") and i["name"].lower() != "primary_doc.xml"]
    if not xmls:
        raise ErroSec(f"13F {acesso} sem tabela em XML")
    return baixar(pasta + xmls[0])


def _nome_ativo(id_, config):
    emp = config["empresas"].get(id_)
    return emp["ticker"] if emp else {"spx": "SPY (ETF do S&P 500)", "ndx": "QQQ (ETF da Nasdaq-100)"}.get(id_, id_.upper())


def mensagem_13f(fundo, envio, atual, anterior, config, url, primeira=False):
    ref = date.fromisoformat(envio["data_ref"]).strftime("%d/%m/%Y") if envio["data_ref"] else "?"
    entregue = date.fromisoformat(envio["data"]).strftime("%d/%m/%Y")
    linhas = []
    for id_ in sorted(set(atual) | set(anterior or {}), key=lambda i: -(atual.get(i, {}).get("valor_usd", 0))):
        agora = atual.get(id_, {}).get("acoes", 0)
        if anterior is None:
            mudanca = ""
        else:
            antes = anterior.get(id_, {}).get("acoes", 0)
            if antes == 0:
                mudanca = " (posição nova)"
            elif agora == 0:
                mudanca = f" (vendeu tudo; tinha {num(antes, 0)} ações)"
            elif agora == antes:
                mudanca = " (sem mudança)"
            else:
                mudanca = f" ({'+' if agora > antes else ''}{num((agora / antes - 1) * 100, 1)}% de ações)"
        if agora:
            linhas.append(f"- {_nome_ativo(id_, config)}: {num(agora, 0)} ações, "
                          f"{usd(atual[id_]['valor_usd'])}{mudanca}")
        else:
            linhas.append(f"- {_nome_ativo(id_, config)}: nenhuma ação{mudanca}")
    corpo = "\n".join(linhas) if linhas else "- Nenhuma das 8 empresas da lista nem SPY/QQQ."
    comparacao = "comparando com o trimestre anterior" if anterior is not None else "sem 13F anterior para comparar"
    titulo = "Carteira mais recente (começando a acompanhar)" if primeira else "Carteira nova"
    return (f"{titulo}: {fundo['nome']} (Formulário 13F com posição em {ref}, entregue à SEC em {entregue}, "
            f"{comparacao}).\n{corpo}\nFonte: {url}\n"
            f"O 13F sai até 45 dias depois do fim do trimestre: mostra o que o fundo tinha semanas atrás, "
            f"não o que tem hoje. {FINAL}")


def checar_13f(config, estado):
    """Devolve (mensagens, novo estado dos fundos)."""
    guardado = dict(estado.get("13f", {}))
    mensagens = []
    for fundo in config["fundos"]:
        todos = envios(fundo["cik"])
        lista = [e for e in todos if e["form"] == "13F-HR"]
        aviso_nt = next((e for e in todos if e["form"] == "13F-NT"), None)
        if aviso_nt and (not lista or aviso_nt["data"] > lista[0]["data"]):
            # 13F-NT: a carteira passou a sair no 13F de outra empresa; o 13F-HR daqui ficou velho
            print(f"Atenção: {fundo['nome']} (CIK {fundo['cik']}) passou a entregar só 13F-NT; "
                  f"a carteira sai por outra empresa. Corrija o CIK em config/sec.yaml.", file=sys.stderr)
            continue
        if not lista or guardado.get(str(fundo["cik"])) == lista[0]["acesso"]:
            continue
        atual = ler_13f(tabela_do_13f(fundo["cik"], lista[0]["acesso"]), config["cusips"])
        anterior = ler_13f(tabela_do_13f(fundo["cik"], lista[1]["acesso"]), config["cusips"]) \
            if len(lista) > 1 else None
        mensagens.append(mensagem_13f(fundo, lista[0], atual, anterior, config,
                                      pasta_envio(fundo["cik"], lista[0]["acesso"]),
                                      primeira=str(fundo["cik"]) not in guardado))
        guardado[str(fundo["cik"])] = lista[0]["acesso"]
    return mensagens, guardado


# ---------- rodada ----------

def carregar_config(caminho=ARQUIVO_CONFIG):
    config = yaml.safe_load(Path(caminho).read_text(encoding="utf-8"))
    config["cusips"] = {str(k).upper(): v for k, v in config["cusips"].items()}
    return config


def rodar(agora=None, pasta=PASTA_DADOS, enviar_fn=None, config=None):
    agora = agora or datetime.now(timezone.utc).replace(microsecond=0)
    config = config or carregar_config()
    arquivo = pasta / ARQUIVO_ESTADO
    estado = json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else {}

    msgs4, novos = checar_form4(config, estado, agora.date())
    msgs13, fundos = checar_13f(config, estado)
    mensagens = msgs4 + msgs13

    enviadas = []
    for m in mensagens:
        if enviar_fn is None:
            print(f"[sem Telegram configurado] mensagem que seria enviada:\n{m}\n")
        else:
            enviar_fn(m)
            enviadas.append(m)
    if enviar_fn is None:
        return mensagens  # modo de teste: não grava o estado, para a próxima rodada ver tudo de novo

    vistos = (estado.get("form4_vistos", []) + novos)[-500:]
    novo_estado = {"atualizado_em_utc": iso(agora), "form4_vistos": vistos, "13f": fundos}
    pasta.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(json.dumps(novo_estado, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return enviadas


def main():
    cred = telegram.credenciais()
    enviar_fn = (lambda texto: telegram.enviar(texto, *cred)) if cred else None
    try:
        mensagens = rodar(enviar_fn=enviar_fn)
    except ErroSec as erro:
        print(f"Não foi possível falar com a SEC: {erro}", file=sys.stderr)
        return 1
    except telegram.ErroTelegram as erro:
        print(f"Não foi possível falar com o Telegram: {erro}", file=sys.stderr)
        return 1
    print(f"SEC: {len(mensagens)} aviso(s) {'enviado(s)' if enviar_fn else 'que seriam enviados'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
