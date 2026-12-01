"""Vigia do Radar Kraken: avisa no Telegram quando alguma peça para de atualizar.

    python -m radar.vigia

Confere:
  1. se o robô parou: dados/painel.json com mais de 12 horas;
  2. se a ponte com o painel do claude.ai quebrou: a página do Notion não pôde ser lida,
     ou ficou mais de 90 minutos atrás do painel.json.

Avisa uma vez quando um problema aparece e uma vez quando ele some (o estado fica em
dados/vigia.json). Quando o robô está atrasado há mais de 3 horas, pede ao workflow para
disparar uma rodada extra do radar (saída "disparar_radar" no GitHub Actions).

O vigia não consegue ver o painel do claude.ai em si (as notícias e sinais das tarefas do
Cowork): isso continua aparecendo como "desatualizado" no próprio painel.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from radar import coletar, notion, telegram
from radar.horario import em_brasilia

LIMITE_ROBO = timedelta(hours=12)
LIMITE_EXTRA = timedelta(hours=3)     # a partir daqui, dispara uma rodada extra do radar
LIMITE_NOTION = timedelta(minutes=90)
FINAL = "Isto é só um aviso de funcionamento do radar. Não é recomendação de investimento."
ACTIONS = "https://github.com/LoMorceli/radar-kraken/actions"


def _quando(momento):
    return em_brasilia(momento).strftime("%d/%m/%Y às %H:%M")


def _horas(delta):
    return f"{delta.total_seconds() / 3600:.1f}".replace(".", ",")


def checar(agora, painel, notion_dados=None, notion_erro=None):
    """Lista de problemas abertos agora: [{id, texto}]."""
    problemas = []
    robo_em = coletar.de_iso(painel["atualizado_em_utc"]) if painel else None
    if robo_em is None or agora - robo_em > LIMITE_ROBO:
        problemas.append({"id": "robo_parado", "texto": (
            "O robô do GitHub não atualiza os preços " +
            (f"desde {_quando(robo_em)} (há {_horas(agora - robo_em)} horas; o limite é 12). "
             if robo_em else "(não achei o dados/painel.json). ") +
            f"Os avisos de preço no Telegram e o painel ficam parados. Confira a aba Actions: {ACTIONS}")})
    if notion_erro:
        problemas.append({"id": "notion_erro", "texto": (
            f"Não consegui ler a página do Notion que alimenta o painel: {notion_erro}. "
            "O painel do claude.ai fica sem preço novo até isso ser resolvido.")})
    elif notion_dados is not None and robo_em is not None:
        try:
            notion_em = coletar.de_iso(notion_dados["atualizado_em_utc"])
        except (KeyError, TypeError, ValueError):
            notion_em = None
        if notion_em is None or robo_em - notion_em > LIMITE_NOTION:
            problemas.append({"id": "notion_atrasado", "texto": (
                "A página do Notion que alimenta o painel está atrasada: " +
                (f"tem os preços de {_quando(notion_em)}, " if notion_em else "não tem preços do robô, ") +
                f"mas o robô já tem os de {_quando(robo_em)}. "
                "O envio para o Notion pode estar falhando: veja o registro da última rodada na aba Actions.")})
    return problemas


def mensagem(novos, resolvidos, agora):
    linhas = [f"Vigia do Radar Kraken, {_quando(agora)} (Brasília):"]
    for p in novos:
        linhas.append("PROBLEMA: " + p["texto"])
    for pid in resolvidos:
        linhas.append("RESOLVIDO: " + {
            "robo_parado": "o robô voltou a atualizar os preços.",
            "notion_erro": "a página do Notion voltou a ser lida.",
            "notion_atrasado": "a página do Notion voltou a acompanhar o robô.",
        }.get(pid, f"{pid} voltou ao normal."))
    linhas.append(FINAL)
    return "\n\n".join(linhas)


def _ler_json(arquivo):
    try:
        return json.loads(arquivo.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def _ler_notion():
    cred = notion.credenciais()
    if not cred:
        return None, None  # ponte não configurada: nada a vigiar
    try:
        return notion.ler(*cred), None
    except notion.ErroNotion as erro:
        return None, str(erro)


def rodar(agora=None, pasta=coletar.PASTA_DADOS, enviar_fn=None, ler_notion=_ler_notion):
    """Devolve (mensagem enviada ou None, disparar rodada extra do radar?)."""
    agora = agora or datetime.now(timezone.utc).replace(microsecond=0)
    painel = _ler_json(pasta / "painel.json")
    notion_dados, notion_erro = ler_notion()
    abertos = {p["id"]: p for p in checar(agora, painel, notion_dados, notion_erro)}

    arquivo_estado = pasta / "vigia.json"
    antes = (_ler_json(arquivo_estado) or {}).get("abertos", {})
    novos = [p for pid, p in abertos.items() if pid not in antes]
    resolvidos = [pid for pid in antes if pid not in abertos]

    texto = None
    if novos or resolvidos:
        texto = mensagem(novos, resolvidos, agora)
        if enviar_fn:
            enviar_fn(texto)  # se falhar, o estado não muda e o aviso sai na próxima vez
        estado = {"abertos": {pid: antes.get(pid, coletar.iso(agora)) for pid in abertos},
                  "conferido_em_utc": coletar.iso(agora)}
        arquivo_estado.write_text(json.dumps(estado, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    robo_em = coletar.de_iso(painel["atualizado_em_utc"]) if painel else None
    disparar = robo_em is None or agora - robo_em > LIMITE_EXTRA
    return texto, disparar


def main():
    cred = telegram.credenciais()
    enviar_fn = (lambda t: telegram.enviar(t, *cred)) if cred else None
    try:
        texto, disparar = rodar(enviar_fn=enviar_fn)
    except telegram.ErroTelegram as erro:
        print(f"Não consegui mandar o aviso do vigia: {erro}", file=sys.stderr)
        return 1
    caminho = os.environ.get("GITHUB_OUTPUT")
    if caminho:
        with open(caminho, "a", encoding="utf-8") as f:
            f.write(f"disparar_radar={'true' if disparar else 'false'}\n")
    print(texto or "Vigia: tudo em dia, nenhum aviso novo.")
    print(f"Rodada extra do radar: {'sim (preços com mais de 3 horas)' if disparar else 'não precisa'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
