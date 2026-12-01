"""Vigia do Radar Kraken: confere cada peça do ciclo, corrige o que dá e avisa o resto no Telegram.

    python -m radar.vigia

Confere:
  1. o robô: dados/painel.json com mais de 12 horas é problema. Com mais de 3 horas,
     o vigia já pede ao workflow uma rodada extra do radar (saída "disparar_radar");
  2. a ponte com o painel do claude.ai: se a página do Notion não puder ser lida ou estiver
     mais de 90 minutos atrás do painel.json, o vigia grava ele mesmo o painel.json no Notion
     e confere de novo. Só avisa se essa correção não resolver;
  3. as tarefas do Cowork (notícias, sinais e textos do painel): elas escrevem a hora da
     última rodada na subpágina "Batimento das tarefas do Cowork". Cripto com mais de 14 horas
     ou ações com mais de 80 horas (fim de semana e feriado incluídos) é problema. O vigia não
     consegue reiniciar o Cowork: só avisa.

Avisa uma vez quando um problema aparece e uma vez quando ele some (estado em dados/vigia.json).
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from radar import coletar, notion, telegram
from radar.horario import em_brasilia

LIMITE_ROBO = timedelta(hours=12)
LIMITE_EXTRA = timedelta(hours=3)
LIMITE_NOTION = timedelta(minutes=90)
LIMITE_COWORK = {"cripto": timedelta(hours=14), "acoes": timedelta(hours=80)}
NOME_TAREFA = {"cripto": "cripto (a cada 6 horas)", "acoes": "ações (durante o pregão)"}
FINAL = "Isto é só um aviso de funcionamento do radar. Não é recomendação de investimento."
ACTIONS = "https://github.com/LoMorceli/radar-kraken/actions"


def _quando(momento):
    return em_brasilia(momento).strftime("%d/%m/%Y às %H:%M")


def _horas(delta):
    return f"{delta.total_seconds() / 3600:.1f}".replace(".", ",")


def _iso_ou_none(texto):
    try:
        return coletar.de_iso(texto)
    except (TypeError, ValueError, AttributeError):
        return None


def problema_notion(painel, notion_dados, notion_erro):
    """Texto do problema da ponte com o Notion, ou None se está tudo certo."""
    if notion_erro:
        return ("notion_erro", f"Não consegui ler a página do Notion que alimenta o painel: {notion_erro}. "
                "O painel do claude.ai fica sem preço novo até isso ser resolvido.")
    robo_em = _iso_ou_none((painel or {}).get("atualizado_em_utc"))
    if notion_dados is None or robo_em is None:
        return None
    notion_em = _iso_ou_none(notion_dados.get("atualizado_em_utc"))
    if notion_em is None or robo_em - notion_em > LIMITE_NOTION:
        return ("notion_atrasado", "A página do Notion que alimenta o painel está atrasada: " +
                (f"tem os preços de {_quando(notion_em)}, " if notion_em else "não tem preços do robô, ") +
                f"mas o robô já tem os de {_quando(robo_em)}, e regravar não resolveu. "
                "Veja o registro da última rodada na aba Actions.")
    return None


def checar(agora, painel, notion_dados=None, notion_erro=None, batimento=None, batimento_erro=None):
    """Lista de problemas abertos agora: [{id, texto}]."""
    problemas = []
    robo_em = _iso_ou_none((painel or {}).get("atualizado_em_utc"))
    if robo_em is None or agora - robo_em > LIMITE_ROBO:
        problemas.append({"id": "robo_parado", "texto": (
            "O robô do GitHub não atualiza os preços " +
            (f"desde {_quando(robo_em)} (há {_horas(agora - robo_em)} horas; o limite é 12). "
             if robo_em else "(não achei o dados/painel.json). ") +
            f"Os avisos de preço no Telegram e o painel ficam parados. Confira a aba Actions: {ACTIONS}")})
    pn = problema_notion(painel, notion_dados, notion_erro)
    if pn:
        problemas.append({"id": pn[0], "texto": pn[1]})
    if batimento_erro:
        problemas.append({"id": "cowork_sem_batimento", "texto": (
            f"Não consegui ler o batimento das tarefas do Cowork no Notion: {batimento_erro}.")})
    elif batimento is not None:
        for tarefa, limite in LIMITE_COWORK.items():
            em = _iso_ou_none(batimento.get(tarefa))
            if em is None or agora - em > limite:
                problemas.append({"id": f"cowork_{tarefa}", "texto": (
                    f"A tarefa do Cowork de {NOME_TAREFA[tarefa]} não roda " +
                    (f"desde {_quando(em)} (há {_horas(agora - em)} horas). " if em else "(sem registro). ") +
                    "Notícias, sinais e textos do painel ficam parados (os preços continuam ao vivo). "
                    "Ela só roda com o computador ligado e o app Claude aberto: confira o Cowork.")})
    return problemas


RESOLVIDO = {
    "robo_parado": "o robô voltou a atualizar os preços.",
    "notion_erro": "a página do Notion voltou a ser lida.",
    "notion_atrasado": "a página do Notion voltou a acompanhar o robô.",
    "cowork_sem_batimento": "o batimento do Cowork voltou a ser lido.",
    "cowork_cripto": "a tarefa de cripto do Cowork voltou a rodar.",
    "cowork_acoes": "a tarefa de ações do Cowork voltou a rodar.",
}


def mensagem(novos, resolvidos, agora, corrigidos=()):
    linhas = [f"Vigia do Radar Kraken, {_quando(agora)} (Brasília):"]
    linhas += ["PROBLEMA: " + p["texto"] for p in novos]
    linhas += ["RESOLVIDO: " + RESOLVIDO.get(pid, f"{pid} voltou ao normal.") for pid in resolvidos]
    linhas += ["CORRIGIDO SOZINHO: " + c for c in corrigidos]
    linhas.append(FINAL)
    return "\n\n".join(linhas)


def _ler_json(arquivo):
    try:
        return json.loads(arquivo.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


class Notion:
    """Acesso ao Notion usado pelo vigia (trocado por um falso nos testes)."""

    def __init__(self, cred):
        self.cred = cred

    def ler(self):
        try:
            return notion.ler(*self.cred), None
        except notion.ErroNotion as erro:
            return None, str(erro)

    def publicar(self, dados):
        try:
            notion.publicar(dados, *self.cred)
            return True
        except notion.ErroNotion as erro:
            print(f"Aviso: a correção do Notion falhou: {erro}", file=sys.stderr)
            return False

    def batimentos(self):
        try:
            return notion.batimentos(*self.cred), None
        except notion.ErroNotion as erro:
            return None, str(erro)


def rodar(agora=None, pasta=coletar.PASTA_DADOS, enviar_fn=None, conexao=None):
    """Devolve (mensagem enviada ou None, disparar rodada extra do radar?)."""
    agora = agora or datetime.now(timezone.utc).replace(microsecond=0)
    painel = _ler_json(pasta / "painel.json")
    corrigidos = []

    notion_dados = notion_erro = batimento = batimento_erro = None
    if conexao:  # sem NOTION_TOKEN/NOTION_PAGE_ID não há ponte para vigiar
        notion_dados, notion_erro = conexao.ler()
        if painel and problema_notion(painel, notion_dados, notion_erro):
            if conexao.publicar(painel):  # correção automática: regrava o painel.json no Notion
                notion_dados, notion_erro = conexao.ler()
                if not problema_notion(painel, notion_dados, notion_erro):
                    corrigidos.append("a página do Notion estava atrasada ou ilegível e foi regravada "
                                      f"com os preços de {_quando(coletar.de_iso(painel['atualizado_em_utc']))}.")
        batimento, batimento_erro = conexao.batimentos()

    abertos = {p["id"]: p for p in checar(agora, painel, notion_dados, notion_erro, batimento, batimento_erro)}
    arquivo_estado = pasta / "vigia.json"
    antes = (_ler_json(arquivo_estado) or {}).get("abertos", {})
    novos = [p for pid, p in abertos.items() if pid not in antes]
    resolvidos = [pid for pid in antes if pid not in abertos]

    texto = None
    if novos or resolvidos or corrigidos:
        texto = mensagem(novos, resolvidos, agora, corrigidos)
        if enviar_fn:
            enviar_fn(texto)  # se falhar, o estado não muda e o aviso sai na próxima vez
    if novos or resolvidos:
        estado = {"abertos": {pid: antes.get(pid, coletar.iso(agora)) for pid in abertos},
                  "conferido_em_utc": coletar.iso(agora)}
        arquivo_estado.write_text(json.dumps(estado, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    robo_em = _iso_ou_none((painel or {}).get("atualizado_em_utc"))
    disparar = robo_em is None or agora - robo_em > LIMITE_EXTRA
    return texto, disparar


def main():
    cred = telegram.credenciais()
    enviar_fn = (lambda t: telegram.enviar(t, *cred)) if cred else None
    cred_notion = notion.credenciais()
    try:
        texto, disparar = rodar(enviar_fn=enviar_fn, conexao=Notion(cred_notion) if cred_notion else None)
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
