"""Robô do relatório "Ações de usuários" do Seenc → Central de Operações (Supabase).

Uso (o GitHub Actions chama assim; dá para rodar no computador também):
  python -m robo.main                        # completo: login → pede → baixa → sobe para o portal
  python -m robo.main --modo diagnostico     # só fotografa as telas (para ajustar seletores)
  python -m robo.main --modo so_carga --pasta saida/arquivos   # só lê arquivos já baixados e sobe

Configuração por variáveis de ambiente (Secrets/Variables do GitHub):
  SEENC_URL_LOGIN, SEENC_URL_ACOES, SEENC_URL_ATIVIDADES (opcionais: o padrão é wms.seenc.com.br, o mesmo site para as 3 lojas)
  SEENC_USUARIO_DIGOS / SEENC_SENHA_DIGOS, ..._CACAL, ..._DROSA (cada loja tem o seu Seenc: muda só o login)
  ROBO_LOJAS (padrão DIGOS,CACAL,DROSA), PORTAL_API_URL, PORTAL_ROBO_SECRET, PORTAL_CHAVE_PUBLICA
  PERIODO: um dos períodos prontos do Seenc (hoje, ontem, ultimos_7, ultimos_15, semana_atual, semana_anterior, mes_atual, mes_anterior)
           ou personalizado (datas em PERIODO_DE / PERIODO_ATE, dd/mm/aaaa; o robô pede um mês de cada vez pelo calendário)
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .leitor import LOJAS, ler_relatorio, sem_acento
from .portal import ErroPortal, Portal

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / 'saida'
# as ações da lista do Seenc; "Todas" no usuarios.csv vira esta lista
ACOES_SEENC = ['Separações', 'Movimentações', 'Alocações', 'Inventários', 'Conferência para expedição']
# 27/11/2026: o Seenc não tinha "Exportar planilha" para Movimentações. 15/12/2026: corrigido pelo Seenc, Movimentações entrou na coleta.
# Ação que voltar a ficar sem exportação entra aqui (o robô pula sem dar erro)
SEM_EXPORTACAO: set[str] = set()
# totalizadores (Central de relatórios › Expedição): dizem quem trabalhou em cada dia, de todos os usuários de uma vez.
# Para essas 3 ações o robô só pede o detalhado de quem aparece lá (não depende do usuarios.csv; quem tem ativo=N continua de fora).
TIPO_DA_ACAO = {'Separações': 'separacao', 'Alocações': 'alocacao', 'Inventários': 'inventario', 'Conferência para expedição': 'conferencia', 'Movimentações': 'movimentacao'}
TOTALIZADORES = {'Separações': 'Separação por operador', 'Alocações': 'Alocação por operador', 'Conferência para expedição': 'Conferência por operador'}
MESES = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro']
USAR_TOTALIZADOR = os.environ.get('ROBO_TOTALIZADOR', '1').strip() not in ('0', 'nao', 'não', 'N')
URLS_PADRAO = {
    'SEENC_URL_LOGIN': 'https://wms.seenc.com.br/login',
    'SEENC_URL_ACOES': 'https://wms.seenc.com.br/app/relatorios/acoes-de-usuarios',
    'SEENC_URL_ATIVIDADES': 'https://wms.seenc.com.br/app/minhas-atividades',
    'SEENC_URL_EXPEDICAO': 'https://wms.seenc.com.br/app/relatorios/expedicao',
    'SEENC_URL_ESTOQUE': 'https://wms.seenc.com.br/app/relatorios/estoque',
    'SEENC_URL_CENTRAL': 'https://wms.seenc.com.br/app/relatorios',
    'SEENC_URL_VENDAS': 'https://wms.seenc.com.br/app/relatorios/vendas',
}
# trava de segurança: um arquivo de estoque com menos linhas que isso NÃO substitui o estoque do portal (protege contra arquivo vazio/cortado)
MIN_LINHAS_ESTOQUE = int(os.environ.get('ROBO_MIN_ESTOQUE', '50') or 50)
# pede até N exportações e baixa juntas (cabem na 1ª página de Minhas atividades, 25 cartões). ROBO_LOTE=1 = um por vez.
LOTE_PEDIDOS = max(1, min(int(os.environ.get('ROBO_LOTE', '10') or 10), 20))
_log_linhas: list[str] = []


def log(msg: str) -> None:
    linha = f'[{datetime.now(ZoneInfo("America/Sao_Paulo")):%H:%M:%S}] {msg}'
    print(linha, flush=True)
    _log_linhas.append(linha)


VERSAO_ROBO = '2026-12-28a'   # aparece na 1ª linha do log: confirma que o GitHub está rodando os arquivos novos
LIMITE_SEENC_DIAS = int(os.environ.get('ROBO_LIMITE_DIAS', '180'))   # janela de consulta do Seenc (erro "limite de 180 dias")


def data_br(t: str):
    """Aceita 01/09/2026, 1/9/2026 ou 2026-09-01."""
    t = (t or '').strip()
    for f in ('%d/%m/%Y', '%Y-%m-%d', '%d-%m-%Y'):
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            pass
    raise SystemExit(f'Data inválida: "{t}" (use dd/mm/aaaa, ex.: 01/09/2026)')


def periodo_personalizado() -> tuple[str, str]:
    """PERIODO = personalizado: as datas vêm de PERIODO_DE e PERIODO_ATE (campos "De" e "Até" do Run workflow)."""
    hoje = datetime.now(ZoneInfo('America/Sao_Paulo')).date()
    de, ate = data_br(os.environ.get('PERIODO_DE', '')), data_br(os.environ.get('PERIODO_ATE', '') or hoje.isoformat())
    if ate < de:
        de, ate = ate, de
    if ate > hoje:
        ate = hoje
    # o Seenc só deixa consultar "Ações de usuários" dos últimos 180 dias: o que for mais antigo que isso não existe mais em detalhe
    limite = hoje - timedelta(days=LIMITE_SEENC_DIAS - 1)
    if de < limite:
        print(f'⚠ O Seenc só consulta os últimos {LIMITE_SEENC_DIAS} dias: o período começa em {limite:%d/%m/%Y} em vez de {de:%d/%m/%Y}. '
              f'Antes disso, só os relatórios de totais por operador têm o dado.', flush=True)
        de = limite
        if ate < de:
            raise SystemExit(f'Todo o período pedido tem mais de {LIMITE_SEENC_DIAS} dias: o Seenc não deixa mais consultar o detalhe.')
    if (ate - de).days > 185:
        raise SystemExit('Período personalizado de no máximo 186 dias (6 meses) por execução: divida em duas rodadas.')
    return de.isoformat(), ate.isoformat()


def blocos_mensais(ini: str, fim: str) -> list[tuple[str, str]]:
    """Divide o período em pedaços de no máximo um mês do calendário (o totalizador do Seenc é por mês e exportação menor fica pronta antes)."""
    a, b, out = date.fromisoformat(ini), date.fromisoformat(fim), []
    while a <= b:
        prox = (a.replace(day=28) + timedelta(days=4)).replace(day=1)
        f = min(b, prox - timedelta(days=1))
        out.append((a.isoformat(), f.isoformat()))
        a = prox
    return out


def periodo_datas(periodo: str) -> tuple[str, str]:
    """As datas que o período pronto do Seenc cobre (para registrar a carga no portal)."""
    if periodo.startswith('datas:'):
        _, a, b = periodo.split(':')
        return a, b
    if periodo == 'personalizado':
        return periodo_personalizado()
    hoje = datetime.now(ZoneInfo('America/Sao_Paulo')).date()
    seg = hoje - timedelta(days=hoje.weekday())   # o Seenc mostra a semana de domingo a sábado; a carga aceita qualquer intervalo
    dom = hoje - timedelta(days=(hoje.weekday() + 1) % 7)
    p = {
        'hoje': (hoje, hoje),
        'ontem': (hoje - timedelta(days=1), hoje - timedelta(days=1)),
        'ultimos_7': (hoje - timedelta(days=6), hoje),      # "20/11/2026 - Hoje" em 26/11: inclui hoje
        'ultimos_15': (hoje - timedelta(days=14), hoje),
        'semana_atual': (dom, hoje),
        'semana_anterior': (dom - timedelta(days=7), dom - timedelta(days=1)),
        'mes_atual': (hoje.replace(day=1), hoje),
        'mes_anterior': ((hoje.replace(day=1) - timedelta(days=1)).replace(day=1), hoje.replace(day=1) - timedelta(days=1)),
    }.get(periodo)
    if not p:
        raise SystemExit(f'PERIODO inválido: {periodo}')
    del seg
    return p[0].isoformat(), p[1].isoformat()


def ler_texto(arq: Path) -> str:
    """Lê o usuarios.csv linha a linha em UTF-8 ou no formato do Excel/Windows (cp1252), mesmo misturado."""
    linhas = []
    for l in arq.read_bytes().split(b'\n'):
        try:
            linhas.append(l.decode('utf-8'))
        except UnicodeDecodeError:
            linhas.append(l.decode('cp1252'))
    return '\n'.join(x.rstrip('\r') for x in linhas).lstrip('\ufeff')


def ler_usuarios(arq: Path, loja: str) -> list[tuple[str, str]]:
    """config/usuarios.csv: loja;usuario;acoes;ativo  (ações separadas por vírgula, com o nome igual ao da tela do Seenc)."""
    pares = []
    canon = {sem_acento(x): x for x in ACOES_SEENC}
    for r in csv.DictReader(io.StringIO(ler_texto(arq)), delimiter=';'):
        if True:
            if str(r.get('ativo', 'S')).strip().upper() not in ('S', 'SIM', '1', 'X'):
                continue
            if str(r.get('loja', '')).strip().upper() != loja:
                continue
            # aceita sem acento / maiúsculas diferentes: "conferencia para expedicao" vira o nome da tela do Seenc
            acoes = [canon.get(sem_acento(a), a.strip()) for a in str(r.get('acoes', '')).split(',') if a.strip()]
            if any(sem_acento(a) in ('todas', 'tudo', '*') for a in acoes):
                acoes = ACOES_SEENC
            acoes = [a for a in acoes if a not in SEM_EXPORTACAO]
            for acao in acoes:
                if str(r.get('usuario', '')).strip():
                    pares.append((r['usuario'].strip(), acao))
    # agrupa por ação: o campo Ação só muda quando troca de ação (menos cliques)
    ordem = {a: i for i, a in enumerate(ACOES_SEENC)}
    return sorted(dict.fromkeys(pares), key=lambda p: (ordem.get(p[1], 99), p[0]))


def nomes_cadastrados(arq: Path, loja: str) -> set[str]:
    """Todos os nomes da loja no usuarios.csv, ativos ou não (ativo=N serve para calar o aviso de quem não interessa)."""
    return {' '.join(str(r.get('usuario', '')).split()).lower() for r in csv.DictReader(io.StringIO(ler_texto(arq)), delimiter=';')
            if str(r.get('loja', '')).strip().upper() == loja}


def meses_do_periodo(ini: str, fim: str) -> list[tuple[int, int]]:
    """(ano, mês) de cada mês que o período toca (ex.: "ontem" no dia 1º = mês anterior)."""
    a, m = int(ini[:4]), int(ini[5:7])
    fa, fm = int(fim[:4]), int(fim[5:7])
    out = []
    while (a, m) <= (fa, fm):
        out.append((a, m))
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
    return out


def ler_totalizador(arq: Path, ini: str, fim: str, meses: list | None = None) -> tuple[str, set[str]]:
    """Qual ação é (pelo nome do arquivo ou pela 3ª coluna) e quem teve registro entre ini e fim."""
    from .leitor import dia_seenc, ler_tabela
    tab = ler_tabela(arq)
    if not tab:
        return '', set()
    cab = [sem_acento(c) for c in tab[0] if str(c).strip()]
    nome = sem_acento(arq.name)
    # totalizador = "Dia; Usuário; <contagem>". Qualquer outra coisa (ex.: uma exportação de Ações de usuários que caiu aqui) é recusada
    i_dia = next((i for i, c in enumerate(cab) if c in ('dia', 'data')), -1)
    i_usr = next((i for i, c in enumerate(cab) if c in ('usuario', 'operador')), -1)
    if len(cab) > 4 or i_dia < 0 or i_usr < 0 or 'acoes-usuario' in nome:
        raise ValueError(f'não é um totalizador (colunas: {", ".join(tab[0][:6])}…)')
    m = re.search(r'relatorio-(separacao|alocacao|conferencia)-operador', nome)
    pistas = (m.group(1) if m else '') + ' ' + ' '.join(cab[i_usr + 1:])
    acao = ('Separações' if re.search(r'separa', pistas) else 'Alocações' if re.search(r'aloca', pistas)
            else 'Conferência para expedição' if re.search(r'confer', pistas) else '')
    pessoas = set()
    if meses:   # totalizador de outro mês (cartão antigo de outra execução) não serve: sairia "ninguém trabalhou"
        no_arq = {str(dia_seenc(l[i_dia]) or '')[:7] for l in tab[1:] if len(l) > i_dia and dia_seenc(l[i_dia])}
        pedidos = {f'{a:04d}-{m:02d}' for a, m in meses}
        if no_arq and not (no_arq & pedidos):
            raise ValueError(f'totalizador de outro mês ({", ".join(sorted(no_arq))})')
    for l in tab[1:]:
        if len(l) <= max(i_dia, i_usr):
            continue
        d = dia_seenc(l[i_dia])
        qtd = next((x for x in l[i_usr + 1:] if str(x).strip()), '0')
        try:
            tem = float(str(qtd).replace('.', '').replace(',', '.')) > 0
        except ValueError:
            tem = True
        if d and ini <= d <= fim and tem and str(l[i_usr]).strip():
            pessoas.add(' '.join(str(l[i_usr]).split()))
    return acao, pessoas


def eh_totalizador(arq: Path) -> bool:
    try:
        ler_totalizador(arq, '0000-00-00', '9999-99-99')
        return True
    except Exception:
        return False


def nomes_inativos(arq: Path, loja: str) -> set[str]:
    return {' '.join(str(r.get('usuario', '')).split()).lower() for r in csv.DictReader(io.StringIO(ler_texto(arq)), delimiter=';')
            if str(r.get('loja', '')).strip().upper() == loja and str(r.get('ativo', 'S')).strip().upper() not in ('S', 'SIM', '1', 'X')}


def subir(arquivos: list[Path], ini: str, fim: str, loja_fixa: str = '') -> tuple[list[str], int]:
    portal = Portal(os.environ.get('PORTAL_API_URL', ''), os.environ.get('PORTAL_ROBO_SECRET', ''), os.environ.get('PORTAL_CHAVE_PUBLICA', ''))
    loja_padrao = os.environ.get('LOJA_PADRAO', '').strip().upper()
    grupos: dict[tuple[str, str], list[dict]] = {}
    resumo, erros = [], 0
    from .leitor import eh_estoque, eh_vendas
    for arq in arquivos:
        if eh_totalizador(arq):
            log(f'· {arq.name}: totalizador que chegou atrasado (ignorado)')
            continue
        # Minhas atividades é da empresa toda: relatórios de estoque/vendas pedidos por outra rodada ou por alguém do time
        # aparecem como "novos" junto com os nossos. Não são Ações de usuários: ignora sem contar como erro
        if eh_estoque(arq) or eh_vendas(arq):
            log(f'· {arq.name}: relatório de estoque/vendas de outra rodada (ignorado)')
            continue
        try:
            r = ler_relatorio(arq, loja_padrao, loja_fixa)
        except Exception as e:   # um arquivo ruim não derruba os outros
            log(f'✗ {arq.name}: {e}')
            erros += 1
            continue
        if r['vazio']:
            log(f'· {arq.name}: sem linhas')
            continue
        sem_loja = [l for l in r['linhas'] if l['cnpj_id'] not in LOJAS]
        if sem_loja:
            log(f'✗ {arq.name}: {len(sem_loja)} linha(s) sem loja ficaram de fora')
            erros += 1
        for l in r['linhas']:
            if l['cnpj_id'] in LOJAS:
                grupos.setdefault((r['tipo'], l['cnpj_id']), []).append(l)
        log(f'✓ {arq.name}: {r["tipo"]}, {len(r["linhas"])} linha(s) · {r["mapa"]}')
    for (tipo, loja), linhas in sorted(grupos.items()):
        dias = sorted({l['dia'] for l in linhas})
        p_ini, p_fim = min(ini, dias[0]), max(fim, dias[-1])
        try:
            res = portal.carregar(tipo, loja, p_ini, p_fim, f'robô Seenc {ini}..{fim}', linhas)
            msg = f'{tipo} · {loja} · {p_ini} a {p_fim}: {len(linhas)} linha(s) → {res["novas"]} novas, {res["atualizadas"]} atualizadas, {res["iguais"]} iguais'
            log('⇪ ' + msg)
            resumo.append(msg)
        except ErroPortal as e:
            log(f'✗ carga {tipo} {loja}: {e}')
            erros += 1
    return resumo, erros


def totalizadores(s, url_exp: str, url_ativ: str, acoes: list[str], ini: str, fim: str, loja: str, extras: list) -> dict[str, set[str]]:
    """Pede os totalizadores, baixa e devolve {ação: pessoas com registro no período}. Se falhar, devolve o que conseguiu
    (as ações que faltarem continuam pelo usuarios.csv: o totalizador economiza, mas não pode impedir a coleta)."""
    from .navegador import Bloqueio, pausa
    meses = meses_do_periodo(ini, fim)
    nao_confirmados = s.tot_velhos = []   # ações cujo totalizador não foi gerado agora (usa um de antes + usuarios.csv)
    try:
        for ac in acoes:
            for ano, mes in meses:
                try:
                    s.solicitar_totalizador(url_exp, TOTALIZADORES[ac], MESES[mes - 1], ano)
                    s.esperados += 1   # se precisou de 2 cliques e saiu um cartão a mais, ele é baixado depois e ignorado
                except Bloqueio:
                    raise
                except Exception as e:
                    # o Seenc não gera de novo um relatório igual ao que já foi pedido há pouco: procura o que já existe
                    s.foto(f'totalizador_{ac}')
                    log(f'· {loja} · {TOTALIZADORES[ac]} {MESES[mes - 1]}: {str(e).splitlines()[0][:200]}. Vou procurar um já gerado.')
                    nao_confirmados.append(ac)
                pausa(1, 2)
        arqs = s.baixar_novas(url_ativ, 1, espera_max_s=300, pasta='totalizadores') if s.esperados else []
        if nao_confirmados:
            # o texto exato do cartão do totalizador não é conhecido: pega os que não são de "Ações de usuários" e o conteúdo decide
            arqs += s.baixar_por_texto(url_ativ, r'operador|relat[oó]rio|expedi', 50, 'totalizadores', limite=3 * len(meses) + 3, nao=r'A[cç][oõ]es de usu')
    except Bloqueio:
        raise
    except Exception as e:
        s.foto('totalizador')
        log(f'⚠ {loja}: totalizador falhou ({str(e).splitlines()[0][:160]}). Sigo pelo usuarios.csv.')
        return {}
    quem: dict[str, set[str]] = {}
    for arq in arqs:
        if not eh_totalizador(arq):   # é uma exportação de Ações de usuários que chegou atrasada (dado válido)
            extras.append(arq)
            continue
        try:
            ac, pessoas = ler_totalizador(arq, ini, fim, meses)
        except Exception as e:
            log(f'· {arq.name}: ignorado ({e})')
            continue
        if ac in acoes:
            quem.setdefault(ac, set()).update(pessoas)
        else:
            log(f'· {arq.name}: totalizador de outra ação (ignorado)')
    log(f'{loja}: totalizador → ' + ' · '.join(f'{ac}: {len(quem[ac])} pessoa(s)' if ac in quem else f'{ac}: (sem arquivo, vai pelo usuarios.csv)' for ac in acoes))
    return quem


def estoque_loja(s, loja: str, url_est: str, url_central: str, url_ativ: str, modo: str) -> tuple[str, int]:
    """Pede o "Estoque alocado por variação e posição", baixa e substitui o estoque da loja no portal. Devolve (resumo, erros)."""
    from .leitor import ler_estoque
    t0 = time.time()
    # o título do cartão em Minhas atividades tem hora sem segundos: aceita o que foi gerado a partir de 2 min antes do pedido
    desde = (datetime.now(ZoneInfo('America/Sao_Paulo')) - timedelta(minutes=2)).replace(tzinfo=None, second=0, microsecond=0)
    ok = s.solicitar_estoque(url_est, url_central)
    if not ok:   # o Seenc pode recusar um relatório igual pedido há pouco: aceita um gerado nos últimos 30 min
        desde -= timedelta(minutes=28)
    # 22/12: com o pedido recusado, o relatório novo não vem: antes o robô esperava 15 min à toa (rodada de 21 min). Agora 3 min.
    arq = s.baixar_estoque_recente(url_ativ, desde, espera_max_s=900 if ok else 180)
    if not arq:
        if not ok:
            return (f'✗ {loja} · estoque: o Seenc não aceitou o pedido do relatório (sem "Relatório solicitado com sucesso") e não há um gerado '
                    f'nos últimos 30 min. O estoque do portal continua o anterior: tente de novo mais tarde ou suba o arquivo do Seenc'), 1
        return f'✗ {loja} · estoque: o relatório não ficou pronto no Seenc a tempo (o estoque do portal continua o anterior)', 1
    linhas = ler_estoque(arq)
    pares = sum(l['qtd'] for l in linhas)
    if len(linhas) < MIN_LINHAS_ESTOQUE:
        return (f'✗ {loja} · estoque: o arquivo veio com só {len(linhas)} linha(s) com saldo (mínimo {MIN_LINHAS_ESTOQUE}). '
                f'NÃO substituí o estoque do portal: confira no Seenc'), 1
    if modo == 'teste':
        return f'TESTE {loja} · estoque: {len(linhas)} linhas, {pares:,.0f} pares lidos de {arq.name} em {(time.time() - t0) / 60:.1f} min (nada enviado)'.replace(',', '.'), 0
    portal = Portal(os.environ.get('PORTAL_API_URL', ''), os.environ.get('PORTAL_ROBO_SECRET', ''), os.environ.get('PORTAL_CHAVE_PUBLICA', ''))
    try:
        r = portal.carregar_estoque(loja, f'robô Seenc · {arq.name}', linhas)
    except ErroPortal as e:
        if 'CONFERIR_LOJA' in str(e):
            return (f'✗ {loja} · estoque: o portal desconfiou que o arquivo não é desta loja (SKUs muito diferentes do estoque atual). '
                    f'Confira se o login SEENC_USUARIO_{loja} é mesmo da {loja}. Nada foi substituído.'), 1
        return f'✗ {loja} · estoque: falha ao enviar ao portal ({e})', 1
    return f'{loja} · estoque: {r["gravadas"]} linhas, {pares:,.0f} pares → estoque do portal substituído ({(time.time() - t0) / 60:.1f} min)'.replace(',', '.'), 0


def enderecos_loja(s, loja: str, url_ativ: str) -> tuple[str, int]:
    """Exporta os endereços cadastrados do armazém da loja (as 3 lojas: Padrão, desde 27/12), baixa e substitui no portal."""
    from . import seletores as SEL
    from .leitor import ler_enderecos
    t0 = time.time()
    armazem = SEL.ARMAZEM_LOJA.get(loja, 'Padrão')
    url_end = os.environ.get('SEENC_URL_ENDERECOS', '').strip() or SEL.URL_ENDERECOS
    n0 = s.total_atividades(url_ativ)
    s.exportar_enderecos(url_end, armazem)
    arq = s.baixar_enderecos(url_ativ, n0)
    if not arq:
        return f'✗ {loja} · endereços: a exportação não ficou pronta no Seenc em 10 min (o cadastro do portal continua o anterior)', 1
    linhas = ler_enderecos(arq)
    ativos = sum(1 for l in linhas if 'inativ' not in l.get('status', '').lower())
    portal = Portal(os.environ.get('PORTAL_API_URL', ''), os.environ.get('PORTAL_ROBO_SECRET', ''), os.environ.get('PORTAL_CHAVE_PUBLICA', ''))
    try:
        r = portal.carregar_enderecos(loja, f'robô Seenc · {arq.name}', linhas)
    except ErroPortal as e:
        return f'✗ {loja} · endereços ({armazem}): {len(linhas)} lidos, mas o portal recusou ({e})', 1
    return (f'{loja} · endereços ({armazem}): {r["linhas"]} cadastrados, {r["ativos"]} ativos, {r["predios"]} prédios → cadastro do portal substituído '
            f'({(time.time() - t0) / 60:.1f} min)'), 0


def vendas_loja(s, loja: str, url_vendas: str, url_ativ: str, modo: str) -> tuple[list[str], int]:
    """Baixa o "Vendas por variação" do mês corrente (e do anterior nos 3 primeiros dias, para fechar o mês) e substitui no portal.

    O relatório é por mês: o portal usa a parte proporcional de cada mês na janela da curva do Ressuprimento.
    Rodando de manhã cedo, o mês corrente conta até ontem (as vendas da madrugada de hoje entram junto, é pouco).
    """
    from calendar import monthrange
    from . import seletores as SEL
    from .leitor import ler_vendas, eh_vendas
    from .navegador import Bloqueio
    agora = datetime.now(ZoneInfo('America/Sao_Paulo'))
    hoje_br = agora.strftime('%d/%m/%Y')
    meses: list[tuple[int, int, int]] = []   # (ano, mês, dias cobertos)
    if agora.day > 1:
        meses.append((agora.year, agora.month, agora.day - 1 if agora.hour < 12 else agora.day))
    if agora.day <= 3:
        a, m = (agora.year, agora.month - 1) if agora.month > 1 else (agora.year - 1, 12)
        meses.append((a, m, monthrange(a, m)[1]))
    msgs, erros = [], 0
    portal = None if modo == 'teste' else Portal(os.environ.get('PORTAL_API_URL', ''), os.environ.get('PORTAL_ROBO_SECRET', ''), os.environ.get('PORTAL_CHAVE_PUBLICA', ''))
    for ano, mes, dias in meses:
        rot = f'{mes:02d}/{ano}'
        try:
            s.iniciar_contagem(url_ativ)
            confirmou = True
            try:
                s.solicitar_totalizador(url_vendas, SEL.CARTAO_VENDAS, MESES[mes - 1], ano)
                s.esperados += 1
            except Bloqueio:
                raise
            except Exception as e:   # o Seenc não gera de novo um relatório igual pedido há pouco: usa o de hoje, se houver
                confirmou = False
                s.foto(f'vendas_{mes:02d}')
                log(f'· {loja} · vendas {rot}: {str(e).splitlines()[0][:160]}. Vou procurar um gerado hoje.')
            arqs = s.baixar_novas(url_ativ, 1, espera_max_s=600, pasta='vendas') if confirmou else []
            arq = next((a for a in arqs if eh_vendas(a)), None)
            if not arq:
                achados = s.baixar_por_texto(url_ativ, rf'Vendas por varia[cç][aã]o\s*-\s*{mes:02d}/{ano}[\s\S]*{re.escape(hoje_br)}', 900, 'vendas', limite=1)
                arq = next((a for a in achados if eh_vendas(a)), None)
            if not arq:
                msgs.append(f'✗ {loja} · vendas {rot}: o relatório não ficou pronto no Seenc (as vendas do portal continuam as anteriores)')
                erros += 1
                continue
            linhas = ler_vendas(arq)
            pares = sum(l['qtd'] for l in linhas)
            if not linhas:
                msgs.append(f'✗ {loja} · vendas {rot}: o arquivo veio sem vendas. NÃO substituí: confira no Seenc')
                erros += 1
                continue
            if modo == 'teste':
                msgs.append(f'TESTE {loja} · vendas {rot}: {len(linhas)} SKUs, {pares:,.0f} pares ({dias} dia(s)) lidos de {arq.name} (nada enviado)'.replace(',', '.'))
                continue
            r = portal.carregar_vendas(loja, f'{ano}-{mes:02d}', dias, f'robô Seenc · {arq.name}', linhas)
            msgs.append(f'{loja} · vendas {rot}: {r["gravadas"]} SKUs, {pares:,.0f} pares ({dias} dia(s)) → vendas do mês substituídas no portal'.replace(',', '.'))
        except Bloqueio:
            raise
        except Exception as e:
            s.foto(f'vendas_falhou_{mes:02d}')
            msgs.append(f'✗ {loja} · vendas {rot}: {str(e).splitlines()[0][:200]}')
            erros += 1
    return msgs, erros


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--modo', default=os.environ.get('MODO', 'completo'), choices=['completo', 'teste', 'diagnostico', 'so_carga', 'estoque', 'estoque_teste', 'enderecos'])
    ap.add_argument('--pasta', default='')
    ap.add_argument('--visivel', action='store_true', help='abre o navegador na tela (para testar no computador)')
    a = ap.parse_args()
    SAIDA.mkdir(exist_ok=True)
    periodo = os.environ.get('PERIODO', 'hoje').strip() or 'hoje'
    ini, fim = periodo_datas(periodo)
    # período personalizado: pede um mês do calendário de cada vez, escolhendo as datas no calendário do Seenc
    blocos = [(f'datas:{a}:{b}', a, b) for a, b in blocos_mensais(ini, fim)] if periodo == 'personalizado' else [(periodo, ini, fim)]
    log(f'Robô versão {VERSAO_ROBO} · Modo {a.modo} · período {periodo} ({ini} a {fim})' + (f' · só {os.environ["ROBO_ACOES"]}' if os.environ.get('ROBO_ACOES', '').strip() else ''))
    erros = 0
    resumo: list[str] = []

    if a.modo == 'so_carga':
        pasta = Path(a.pasta or SAIDA / 'arquivos')
        arquivos = sorted(p for p in pasta.iterdir() if p.suffix.lower() in ('.xlsx', '.csv'))
        resumo, erros = subir(arquivos, ini, fim)
    else:
        from playwright.sync_api import sync_playwright
        from .navegador import Bloqueio, DivergeTotalizador, Seenc, SemExportar, UsuarioAusente, pausa
        if a.modo in ('completo', 'estoque', 'enderecos') and not (os.environ.get('PORTAL_API_URL', '').strip() and os.environ.get('PORTAL_ROBO_SECRET', '').strip()):
            log('· Portal ainda não configurado (PORTAL_API_URL / PORTAL_ROBO_SECRET): nada foi pedido no Seenc. Rode o modo diagnostico.')
            return 0
        url_login, url_acoes, url_ativ, url_exp, url_est, url_central, url_vendas = (os.environ.get(k, '').strip() or URLS_PADRAO[k] for k in (
            'SEENC_URL_LOGIN', 'SEENC_URL_ACOES', 'SEENC_URL_ATIVIDADES', 'SEENC_URL_EXPEDICAO', 'SEENC_URL_ESTOQUE', 'SEENC_URL_CENTRAL', 'SEENC_URL_VENDAS'))
        com_vendas = os.environ.get('ROBO_VENDAS', '').strip().lower() in ('1', 'true', 'sim', 's')
        # rodada do ressuprimento (12:41): estoque por posição primeiro, depois as separações de hoje
        com_estoque = os.environ.get('ROBO_ESTOQUE', '').strip().lower() in ('1', 'true', 'sim', 's') and a.modo in ('completo', 'teste')
        lojas = [l.strip().upper() for l in os.environ.get('ROBO_LOJAS', 'DIGOS,CACAL,DROSA').split(',') if l.strip().upper() in LOJAS]
        with sync_playwright() as pw:
            nav = pw.chromium.launch(headless=not a.visivel)
            for loja in lojas:   # cada loja tem o seu Seenc: mesmo site, outro login → sessão nova por loja
                usuario, senha = os.environ.get(f'SEENC_USUARIO_{loja}', ''), os.environ.get(f'SEENC_SENHA_{loja}', '')
                if not usuario or not senha:
                    log(f'✗ {loja}: faltam SEENC_USUARIO_{loja} / SEENC_SENHA_{loja} nos Secrets. Loja pulada.')
                    erros += 1
                    continue
                log(f'===== {loja} =====')
                t0 = time.time()
                saida = SAIDA / loja.lower()
                ctx = nav.new_context(accept_downloads=True, locale='pt-BR', timezone_id='America/Sao_Paulo', viewport={'width': 1440, 'height': 900})
                ctx.set_default_timeout(20000)
                s = Seenc(ctx.new_page(), saida, log)
                try:
                    s.login(url_login, usuario, senha)
                    if a.modo == 'enderecos':   # 22/12: Cadastros › Endereços de estoque → base do % de inventário da Gestão - Estoque
                        try:
                            msg, e = enderecos_loja(s, loja, url_ativ)
                        except Bloqueio:
                            raise
                        except Exception as ex:
                            s.foto('enderecos_falhou')
                            msg, e = f'✗ {loja} · endereços: {str(ex).splitlines()[0][:200]} (o cadastro do portal continua o anterior)', 1
                        log(msg)
                        resumo.append(msg)
                        erros += e
                        continue
                    if a.modo in ('estoque', 'estoque_teste'):   # só o retrato do estoque por posição (workflow "Robô Seenc · Estoque")
                        try:
                            msg, e = estoque_loja(s, loja, url_est, url_central, url_ativ, 'teste' if a.modo == 'estoque_teste' else 'completo')
                        except Bloqueio:
                            raise
                        except Exception as ex:
                            s.foto('estoque_falhou')
                            msg, e = f'✗ {loja} · estoque: {str(ex).splitlines()[0][:200]} (o estoque do portal continua o anterior)', 1
                        log(msg)
                        resumo.append(msg)
                        erros += e
                        if com_vendas:   # vendas por variação (curva do Ressuprimento): na rodada da manhã ou quando pedido
                            pausa(2, 4)
                            msgs, e = vendas_loja(s, loja, url_vendas, url_ativ, 'teste' if a.modo == 'estoque_teste' else 'completo')
                            for m_ in msgs:
                                log(m_)
                            resumo.extend(msgs)
                            erros += e
                        continue
                    # 21/12: o estoque (ROBO_ESTOQUE) passou para o FIM da loja, depois das ações. Antes vinha primeiro e, nos minutos
                    # entre o estoque e as separações, o portal via o par já fora do estoque sem saber que o pedido tinha sido separado
                    # (Vendas a enviar mostrava "sem estoque em nenhuma loja" para pedidos já separados).
                    usuarios_csv = RAIZ / 'config' / 'usuarios.csv'
                    no_seenc: list[str] = []
                    try:   # aviso de gente nova no Seenc que ninguém pôs no usuarios.csv (não é erro: só avisa)
                        no_seenc = s.usuarios_do_seenc(url_acoes)
                        conhecidos = nomes_cadastrados(usuarios_csv, loja)
                        novos = [n for n in no_seenc if n.lower() not in conhecidos and n.strip().lower() != 'todos']   # 28/12: "Todos" é opção nova do filtro, não pessoa
                        if a.modo == 'diagnostico':
                            (saida / 'usuarios_no_seenc.txt').write_text('\n'.join(no_seenc), encoding='utf-8')
                            log(f'{loja}: {len(no_seenc)} nome(s) na lista de Usuário do Seenc → saida/{loja.lower()}/usuarios_no_seenc.txt')
                            acoes_tela = s.acoes_do_seenc()
                            (saida / 'acoes_no_seenc.txt').write_text('\n'.join(acoes_tela), encoding='utf-8')
                            faltam = [x for x in ACOES_SEENC if x.lower() not in {y.lower() for y in acoes_tela}]
                            log(f'{loja}: ações no Seenc: {", ".join(acoes_tela) or "(não li)"}' + (f' · ⚠ o robô procura e não achou: {", ".join(faltam)}' if faltam else ''))
                        elif novos:
                            msg = f'⚠ {loja}: {len(novos)} usuário(s) no Seenc fora do usuarios.csv (os dados deles NÃO estão vindo): {", ".join(novos[:15])}'
                            log(msg)
                            resumo.append(msg)
                    except Exception as e:
                        log(f'· {loja}: não consegui ler a lista de usuários do Seenc ({str(e).splitlines()[0][:120]})')
                    if a.modo == 'diagnostico':
                        s.diagnostico({'1_acoes_usuarios': url_acoes, '2_minhas_atividades': url_ativ})
                        continue
                    for periodo_b, ini_b, fim_b in blocos:   # período personalizado: um mês de cada vez (presets: um bloco só)
                        rot_b = f' · {ini_b[8:]}/{ini_b[5:7]} a {fim_b[8:]}/{fim_b[5:7]}/{fim_b[:4]}' if len(blocos) > 1 else ''
                        if rot_b:
                            log(f'----- {loja}{rot_b} -----')
                        pares = ler_usuarios(usuarios_csv, loja)
                        so_acoes = [x.strip().lower() for x in os.environ.get('ROBO_ACOES', '').split(',') if x.strip()]
                        if so_acoes:   # rodada parcial do meio do dia: só as ações pedidas (ex.: Separações)
                            pares = [(u, ac) for u, ac in pares if ac.lower() in so_acoes]
                        alvo_tot = [ac for ac in TOTALIZADORES if not so_acoes or ac.lower() in so_acoes]
                        atrasados: list[Path] = []   # exportações de execuções anteriores que chegaram junto com os totalizadores
                        quem: dict[str, set[str]] = {}
                        s.iniciar_contagem(url_ativ)   # a partir daqui, todo cartão novo em Minhas atividades é nosso (ou atrasado de antes)
                        if USAR_TOTALIZADOR and alvo_tot:
                            quem = totalizadores(s, url_exp, url_ativ, alvo_tot, ini_b, fim_b, loja, atrasados) or {}
                            if quem:
                                # todo mundo que aparece no totalizador entra, inclusive quem está com ativo=N ou já saiu da empresa:
                                # a avaliação histórica precisa de tudo que tem registro (o N só vale para Inventários, que não tem totalizador)
                                # essas ações passam a vir do totalizador; se ele é de mais cedo (o Seenc não gerou de novo), soma com o usuarios.csv
                                velhos = set(getattr(s, 'tot_velhos', []))
                                # 09/12: o totalizador do Seenc pode não ter o dia de hoje (ou vir vazio): aí ele NÃO pode tirar ninguém da coleta.
                                # Ação com 0 pessoa no totalizador, ou período que inclui hoje → o usuarios.csv continua valendo (soma com o totalizador)
                                hoje_s = datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%Y-%m-%d')
                                nao_confia = {ac for ac in quem if not quem[ac] or fim_b >= hoje_s}
                                pares = [(u, ac) for u, ac in pares if ac not in quem or ac in velhos or ac in nao_confia]
                                vazios = [ac for ac in quem if not quem[ac]]
                                if vazios:
                                    msg = f'⚠ {loja}{rot_b}: o totalizador veio sem ninguém em {", ".join(vazios)}: usei a lista do usuarios.csv'
                                    log(msg)
                                    resumo.append(msg)
                                # todos do totalizador entram, inclusive desligados. A leitura da lista de Usuário pode vir
                                # incompleta (a lista do Seenc carrega aos poucos), então não serve para cortar ninguém:
                                # o robô tenta; se o nome não existir no campo Usuário, avisa no resumo (não conta como erro)
                                for ac in alvo_tot:
                                    for u in sorted(quem.get(ac, ()), key=str.lower):
                                        pares.append((u, ac))
                                ordem = {x: i for i, x in enumerate(ACOES_SEENC)}
                                pares = sorted(dict.fromkeys(pares), key=lambda p: (ordem.get(p[1], 99), p[0].lower()))
                        log(f'{loja}{rot_b}: {len(pares)} pedido(s) a fazer (usuário × ação).')
                        if not pares:
                            continue
                        # em lotes: pede até LOTE_PEDIDOS exportações e baixa todas juntas. Não precisa saber qual cartão é de quem:
                        # cada arquivo traz o operador nas linhas e o tipo no cabeçalho; repetir um arquivo também não duplica (chave)
                        arquivos, falhas_seguidas, sem_exportar = list(atrasados), 0, set()
                        st_acao: dict[str, set[str]] = {}   # por ação: 'pedido', 'vazio', 'falha' (para registrar "sem movimento")
                        ausentes: list[str] = []
                        divergencias: list[str] = []
                        for k in range(0, len(pares), LOTE_PEDIDOS):
                            if falhas_seguidas >= 4:   # o mesmo passo falhando sempre: é a tela que mudou, não adianta gastar minutos
                                break
                            lote = pares[k:k + LOTE_PEDIDOS]
                            pedidos = 0
                            for usr, acao in lote:
                                if falhas_seguidas >= 4:
                                    break
                                if acao in sem_exportar:
                                    continue
                                for tentativa in (1, 2):
                                    try:
                                        esperado = sem_acento(usr).lower() in {sem_acento(x).lower() for x in quem.get(acao, ())}
                                        st = s.solicitar(url_acoes, usr, acao, periodo_b, esperado)
                                        falhas_seguidas = 0
                                        st_acao.setdefault(acao, set()).add(st)
                                        if st == 'vazio':
                                            log(f'· {usr} · {acao}: sem registros no período')
                                        else:
                                            pedidos += 1
                                            s.esperados += 1
                                            log(f'→ {usr} · {acao}: pedido')
                                        break
                                    except Bloqueio:
                                        raise
                                    except UsuarioAusente:
                                        ausentes.append(f'{usr} ({acao})')
                                        st_acao.setdefault(acao, set()).add('falha')
                                        log(f'⚠ {usr} · {acao}: não aparece no campo Usuário do Seenc (conta apagada?). Os dados detalhados dele não dá para baixar.')
                                        break
                                    except SemExportar as e:
                                        sem_exportar.add(acao)
                                        msg = f'⚠ {loja} · {acao}: {e}. Pulei esta ação (as linhas existem no Seenc, mas não dá para baixar).'
                                        log(msg)
                                        resumo.append(msg)
                                        s.foto(f'sem_exportar_{acao}')
                                        break
                                    except Exception as e:
                                        s.foto(f'{usr}_{acao}_{tentativa}')
                                        if tentativa == 2:
                                            st_acao.setdefault(acao, set()).add('falha')
                                            falhas_seguidas += 1
                                            if isinstance(e, DivergeTotalizador):
                                                # caso isolado (1 pessoa): aviso, não erro. Muitos casos = filtro errado → vira erro no fim
                                                divergencias.append(f'{usr} ({acao})')
                                                log(f'⚠ {usr} · {acao}: {str(e).splitlines()[0][:200]}')
                                            else:
                                                log(f'✗ {usr} · {acao}: {str(e).splitlines()[0][:200]}')
                                                erros += 1
                                        if tentativa == 1:   # na 2ª tentativa recarrega a tela do zero
                                            s.p.goto(url_ativ, wait_until='domcontentloaded')
                                pausa(1, 2)
                            if pedidos:
                                arquivos += s.baixar_novas(url_ativ, len(arquivos) + 1)
                        if s.faltando():   # exportações pesadas (ex.: conferência do mês) que ainda estavam na fila do Seenc
                            log(f'{loja}: aguardando {s.faltando()} exportação(ões) que ainda estão na fila do Seenc…')
                            arquivos += s.baixar_novas(url_ativ, len(arquivos) + 1, espera_max_s=900)
                        if s.faltando():
                            msg = f'✗ {loja}: {s.faltando()} exportação(ões) pedidas não chegaram a ser baixadas (o Seenc não terminou a tempo). Rode de novo este período.'
                            log(msg)
                            resumo.append(msg)
                            erros += 1
                        if falhas_seguidas >= 4:
                            log(f'✗ {loja}: {falhas_seguidas} pedidos seguidos falharam. Parei esta loja para não gastar minutos (veja os prints em erros/).')
                        log(f'{loja}: {len(arquivos)} arquivo(s) baixado(s).')
                        if divergencias:
                            msg = (f'⚠ {loja}{rot_b}: {len(divergencias)} pessoa(s) com registro no totalizador do Seenc, mas o filtro de Ações de usuários '
                                   f'voltou vazio (confira à mão no Seenc): {", ".join(divergencias[:20])}')
                            log(msg)
                            resumo.append(msg)
                            if len(divergencias) >= 3:
                                log(f'✗ {loja}{rot_b}: divergência em {len(divergencias)} pessoas: o filtro do Seenc pode não estar funcionando (veja os prints vazio_suspeito_*).')
                                erros += 1
                        if ausentes:
                            msg = f'⚠ {loja}{rot_b}: {len(ausentes)} pessoa(s) que o campo Usuário do Seenc não oferece (dados detalhados não baixados): {", ".join(ausentes[:20])}'
                            log(msg)
                            resumo.append(msg)
                        if a.modo == 'teste':   # mede o tempo e confere os arquivos, sem mandar nada para o portal
                            linhas = 0
                            for arq in arquivos:
                                if eh_totalizador(arq):
                                    log(f'· {arq.name}: totalizador que chegou atrasado (ignorado)')
                                    continue
                                try:
                                    rr = ler_relatorio(arq, '', loja)
                                    linhas += len(rr['linhas'])
                                    log(f'✓ {arq.name}: {rr["tipo"] or "vazio"}, {len(rr["linhas"])} linha(s)')
                                except Exception as e:
                                    log(f'✗ {arq.name}: {e}')
                                    erros += 1
                            msg = f'TESTE {loja}{rot_b}: {len(pares)} combinações usuário × ação, {len(arquivos)} arquivo(s), {linhas} linha(s) lidas, {(time.time() - t0) / 60:.1f} min (nada foi enviado ao portal)'
                        else:
                            r, e = subir(arquivos, ini_b, fim_b, loja)
                            resumo += r
                            erros += e
                            # ação em que TODOS os pedidos deram "sem registros": registra o período assim mesmo (carga sem linhas),
                            # para a tela Dados do Seenc mostrar "sem movimento" em vez de "falta"
                            vazias = [ac for ac, st in st_acao.items() if st == {'vazio'}]
                            if vazias:
                                portal = Portal(os.environ.get('PORTAL_API_URL', ''), os.environ.get('PORTAL_ROBO_SECRET', ''), os.environ.get('PORTAL_CHAVE_PUBLICA', ''))
                                for ac in vazias:
                                    try:
                                        portal.carregar(TIPO_DA_ACAO[ac], loja, ini_b, fim_b, f'robô Seenc {ini_b}..{fim_b} (sem registros)', [])
                                        msg = f'{TIPO_DA_ACAO[ac]} · {loja} · {ini_b} a {fim_b}: o Seenc respondeu "sem registros" para todos → registrado como sem movimento'
                                        log('⇪ ' + msg)
                                        resumo.append(msg)
                                    except ErroPortal as e2:
                                        log(f'✗ registro sem movimento {ac} {loja}: {e2}')
                                        erros += 1
                            msg = f'{loja}{rot_b}: {len(pares)} combinações, {len(arquivos)} arquivo(s), {(time.time() - t0) / 60:.1f} min'
                        log(msg)
                        resumo.append(msg)
                    if com_estoque:   # por último: o estoque já reflete as separações que acabaram de subir
                        pausa(2, 4)
                        for tent_est in (1, 2):   # 21/12: uma nova tentativa se a tela falhar (o 2º pedido reaproveita o relatório já gerado)
                            try:
                                msg, e = estoque_loja(s, loja, url_est, url_central, url_ativ, 'teste' if a.modo == 'teste' else 'completo')
                                break
                            except Bloqueio:
                                raise
                            except Exception as ex:
                                s.foto(f'estoque_falhou_{tent_est}')
                                msg, e = f'✗ {loja} · estoque: {str(ex).splitlines()[0][:200]} (o estoque do portal continua o anterior)', 1
                                if tent_est == 1:
                                    log(f'· {loja} · estoque falhou ({str(ex).splitlines()[0][:100]}): tento mais uma vez')
                                    pausa(5, 8)
                        log(msg)
                        resumo.append(msg)
                        erros += e
                except Bloqueio as e:   # para esta loja e segue para a próxima
                    log(f'✗ {loja} PAROU: {e}')
                    s.foto('bloqueio')
                    erros += 1
                finally:
                    ctx.close()
            nav.close()

    (SAIDA / 'log.txt').write_text('\n'.join(_log_linhas), encoding='utf-8')
    resumo_md = os.environ.get('GITHUB_STEP_SUMMARY')
    if resumo_md:
        with open(resumo_md, 'a', encoding='utf-8') as f:
            f.write(f'## Robô Seenc · {periodo} ({ini} a {fim})\n\n' + ('\n'.join(f'- {m}' for m in resumo) or '_nada carregado_') +
                    f'\n\n**{"✗ " + str(erros) + " erro(s): veja o log e o artefato saida" if erros else "✓ sem erros"}**\n')
    return 1 if erros else 0


if __name__ == '__main__':
    sys.exit(main())
