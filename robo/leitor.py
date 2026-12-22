"""Lê o relatório "Ações de usuários" do Seenc (.xlsx ou .csv) e devolve as linhas no formato da carga do portal.

É a mesma lógica da tela Indicadores › Dados do Seenc (função lerRelatorioSeenc do portal), portada para Python,
para que a chave de cada linha seja igual à da carga manual e o portal não duplique nada:
  - separação: chave = pedido|SKU|endereço|início (início em dd/mm/aaaa hh:mm, como no CSV do Seenc)
  - outros tipos: chave = 'h' + hash da linha inteira sem as colunas de status
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path

LOJAS = ['DIGOS', 'CACAL', 'DROSA']


def sem_acento(s: object) -> str:
    t = unicodedata.normalize('NFD', str(s or ''))
    return ''.join(c for c in t if not unicodedata.combining(c)).lower().strip()


def hash_txt(s: str) -> str:
    """Mesmo hash do portal (hashTxt): dois FNV de 32 bits sobre as unidades UTF-16 do texto."""
    a, b = 0x811C9DC5, 0x01000193
    dados = s.encode('utf-16-le')
    for i in range(0, len(dados), 2):
        c = dados[i] | (dados[i + 1] << 8)
        a = ((a ^ c) * 16777619) & 0xFFFFFFFF
        b = ((b ^ c) * 2246822519) & 0xFFFFFFFF
    return f'{a:08x}{b:08x}'


def _celula(v: object) -> str:
    """Valor da planilha no mesmo texto que o CSV do Seenc traria."""
    if v is None:
        return ''
    if isinstance(v, datetime):
        if v.hour == 0 and v.minute == 0 and v.second == 0:
            return v.strftime('%d/%m/%Y')
        return v.strftime('%d/%m/%Y %H:%M:%S' if v.second else '%d/%m/%Y %H:%M')
    if isinstance(v, date):
        return v.strftime('%d/%m/%Y')
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def ler_tabela(caminho: Path) -> list[list[str]]:
    """Primeira aba do .xlsx (ou o .csv) como lista de linhas de texto; ignora linhas vazias."""
    if caminho.suffix.lower() in ('.xlsx', '.xlsm'):
        from openpyxl import load_workbook
        wb = load_workbook(caminho, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        tab = [[_celula(c) for c in linha] for linha in ws.iter_rows(values_only=True)]
        wb.close()
    else:
        bruto = caminho.read_bytes()
        try:
            txt = bruto.decode('utf-8')
        except UnicodeDecodeError:
            txt = bruto.decode('cp1252')
        txt = txt.lstrip('﻿')
        sep = ';' if ';' in txt.split('\n', 1)[0] else ','
        tab = list(csv.reader(io.StringIO(txt), delimiter=sep))
    tab = [l for l in tab if any(str(c).strip() for c in l)]
    # alguns relatórios têm título antes do cabeçalho: começa na 1ª linha com várias colunas preenchidas
    for i, l in enumerate(tab[:10]):
        if sum(1 for c in l if str(c).strip()) >= 4:
            return tab[i:]
    return tab


_DH = re.compile(r'^(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?$')
_D = re.compile(r'^(\d{2})/(\d{2})/(\d{4})')


def ts_seenc(s: str) -> str | None:
    m = _DH.match(str(s or '').strip())
    if not m:
        return None
    return f'{m[3]}-{m[2]}-{m[1]}T{m[4] or "00"}:{m[5] or "00"}:{m[6] or "00"}-03:00'


def dia_seenc(s: str) -> str | None:
    m = _D.match(str(s or '').strip())
    return f'{m[3]}-{m[2]}-{m[1]}' if m else None


def tipo_pelo_cabecalho(cab: list[str]) -> str:
    t = ' | '.join(cab)
    regras = [
        (r'separad[oa] por|separacao iniciada', 'separacao'),
        (r'conferid[oa] por|conferencia iniciada', 'conferencia'),
        (r'inventariad[oa] por|inventario|contad[oa] por', 'inventario'),
        (r'movimentad[oa] por|movid[oa] por|quantidade movimentada|movimentacao', 'movimentacao'),   # 15/12: "Movido por" / "Movido em"
        (r'alocad[oa] por|guardad[oa] por|enderecad[oa] por|alocacao', 'alocacao'),
        (r'recebid[oa] por|recebimento', 'recebimento'),
        (r'expedid[oa] por|expedicao', 'expedicao'),
    ]
    for rx, tipo in regras:
        if re.search(rx, t):
            return tipo
    return ''


def ler_relatorio(caminho: Path, loja_padrao: str = '', loja_fixa: str = '') -> dict:
    """loja_fixa: a loja do login do Seenc (cada loja tem o seu Seenc); vale para todas as linhas do arquivo."""
    tab = ler_tabela(caminho)
    if len(tab) < 2:
        return {'tipo': '', 'linhas': [], 'ignoradas': 0, 'vazio': True, 'mapa': ''}
    largura = max(len(l) for l in tab)
    tab = [list(l) + [''] * (largura - len(l)) for l in tab]
    orig = [str(c).strip() for c in tab[0]]
    cab = [sem_acento(c) for c in orig]
    corpo = tab[1:]
    tipo = tipo_pelo_cabecalho(cab)
    if not tipo:
        raise ValueError(f'Não reconheci o tipo do relatório pelo cabeçalho: {", ".join(orig)}')

    def achar(rx: str) -> int:
        r = re.compile(rx)
        return next((i for i, h in enumerate(cab) if r.search(h)), -1)

    def amostra(i: int) -> str:
        return next((str(x[i]).strip() for x in corpo if str(x[i]).strip()), '')

    tempos = [i for i in range(len(cab)) if re.match(r'^\d{2}/\d{2}/\d{4}', amostra(i)) and not re.search(r'venda|pedido|nascimento|validade|fabricac', cab[i])]
    C = {
        # inventário: tem "Criado por", "Cancelado por", "Ação por"... quem contou é o "Contado por"
        'op': next((i for i in [achar(r'^contad[oa] por$|^inventariad[oa] por$')] if i >= 0), achar(r'( por|^usuario|^operador|^responsavel|^colaborador)$')), 'pedido': achar(r'^pedido$|^numero do pedido$'),
        'mkt': achar(r'^pedido no marketplace$'), 'venda': achar(r'^data da venda$'), 'status': achar(r'^status|^situacao'),
        'conta': achar(r'^conta'), 'canal': achar(r'^canal$'), 'forma': achar(r'^forma de entrega$'), 'perfil': achar(r'^perfil'),
        'motivo': achar(r'^motivo'), 'sku': next((i for i in [achar(r'^sku.*varia')] if i >= 0 and tipo == 'movimentacao'), achar(r'sku')), 'gtin': achar(r'gtin|^ean'), 'produto': achar(r'^produto|^descricao'),
        'qsol': achar(r'^quantidade solicitada|^qtd solicitada'), 'qend': achar(r'quantidade .* no endereco'),
        'end': achar(r'endereco.*origem|^origem|^endereco$|^local$|^posicao$'), 'dest': achar(r'endereco.*destino|^destino'),
    }
    C['ini'] = next((i for i in tempos if 'inici' in cab[i]), -1)
    C['fim'] = next((i for i in tempos if re.search(r'finaliz|termin|conclu', cab[i])), -1)
    C['feito'] = next((i for i in tempos if re.search(r'^contad[oa] em$|^inventariad[oa] em$', cab[i])), None)
    if C['feito'] is None:
        C['feito'] = next((i for i in tempos if re.search(r' em$', cab[i]) and i not in (C['ini'], C['fim'])),
                      next((i for i in tempos if i not in (C['ini'], C['fim'])), -1))
    qtds = [i for i in range(len(cab)) if re.match(r'^(quantidade|qtd|qtde)', cab[i]) and i not in (C['qsol'], C['qend'])]
    C['qtd'] = next((i for i in qtds if re.search(r'separad|movimentad|contad|conferid|alocad|recebid|expedid|inventariad', cab[i])), qtds[-1] if qtds else -1)
    if C['end'] < 0:
        C['end'] = achar(r'endereco')
    if C['op'] < 0 or (C['feito'] < 0 and C['ini'] < 0 and C['fim'] < 0):
        raise ValueError(f'Não achei a coluna do operador ou de data/hora. Colunas: {", ".join(orig)}')

    def v(x: list, k: str) -> str:
        i = C[k]
        return str(x[i]).strip() if i >= 0 else ''

    fixo = tipo == 'separacao'
    linhas, ignoradas = [], 0
    for x in corpo:
        conta = v(x, 'conta')
        loja_conta = (conta.split('_')[-1] if conta else '').upper()
        dia = dia_seenc(v(x, 'feito')) or dia_seenc(v(x, 'fim')) or dia_seenc(v(x, 'ini'))
        operador = v(x, 'op')
        if not dia or not operador:
            ignoradas += 1
            continue
        loja = loja_fixa or (loja_conta if loja_conta in LOJAS else loja_padrao)
        if fixo:
            inicio = (v(x, 'ini') or v(x, 'feito'))[:16]   # minuto, como no CSV
            chave = '|'.join([v(x, 'pedido'), v(x, 'sku'), v(x, 'end'), inicio])
        else:
            partes = ['' if re.match(r'^status|^situacao', cab[i]) else str(x[i]).strip() for i in range(len(orig))]
            chave = 'h' + hash_txt('\u0001'.join(partes))
        l = {
            'cnpj_id': loja, 'chave': chave, 'dia': dia, 'operador': operador,
            'inicio_em': ts_seenc(v(x, 'ini')), 'fim_em': ts_seenc(v(x, 'fim')), 'feito_em': ts_seenc(v(x, 'feito')),
            'pedido': v(x, 'pedido'), 'pedido_mkt': v(x, 'mkt'), 'data_venda': dia_seenc(v(x, 'venda')), 'status_pedido': v(x, 'status'),
            'conta': conta, 'canal': v(x, 'canal'), 'forma_entrega': v(x, 'forma'), 'perfil': v(x, 'perfil'),
            'motivo_abandono': v(x, 'motivo'), 'sku': v(x, 'sku'), 'gtin': v(x, 'gtin'), 'produto': v(x, 'produto'),
            'qtd_solicitada': v(x, 'qsol'), 'qtd': v(x, 'qtd'), 'endereco': v(x, 'end'), 'qtd_endereco': v(x, 'qend'),
            'endereco_destino': v(x, 'dest'),
        }
        if not fixo:
            l['dados'] = {h: str(x[i]).strip() for i, h in enumerate(orig) if str(x[i]).strip()}
        linhas.append(l)
    usadas = {'operador': C['op'], 'data/hora': next((C[k] for k in ('feito', 'fim', 'ini') if C[k] >= 0), -1),
              'quantidade': C['qtd'], 'SKU': C['sku'], 'endereço': C['end']}
    mapa = ' · '.join(f'{k} = "{orig[i]}"' for k, i in usadas.items() if i >= 0)
    return {'tipo': tipo, 'linhas': linhas, 'ignoradas': ignoradas, 'vazio': not linhas, 'mapa': mapa}


def ler_estoque(caminho: Path) -> list[dict]:
    """Relatório "Estoque alocado por variação e posição" (Armazém; Bloco; Rua; Prédio; Andar; Apartamento; Posição; GTIN; SKU;
    Produto; Produto inativo; Quantidade alocada) → linhas da carga de estoque do portal (mesma leitura do upload manual)."""
    tab = ler_tabela(caminho)
    if not tab:
        raise ValueError('arquivo vazio')
    cab = [sem_acento(c) for c in tab[0]]
    def col(*nomes):
        return next((i for i, c in enumerate(cab) if c in nomes), -1)
    i_pos, i_sku, i_q = col('posicao', 'endereco', 'path_endereco'), col('sku'), col('quantidade alocada', 'estq_fisico')
    i_gtin, i_prod, i_ar = col('gtin'), col('produto'), col('armazem')
    if min(i_pos, i_sku, i_q) < 0:
        raise ValueError(f'não é o "Estoque alocado por posição" (colunas: {", ".join(tab[0][:8])}…)')
    def num(v):
        t = str(v or '').strip().replace('.', '').replace(',', '.')
        try:
            return float(t)
        except ValueError:
            return 0.0
    out = []
    for l in tab[1:]:
        g = lambda i: str(l[i]).strip() if 0 <= i < len(l) else ''
        pos, q = g(i_pos).upper(), num(g(i_q))
        if not pos or q <= 0 or not g(i_sku):
            continue
        m = re.search(r'AR(\d+)', pos)
        out.append({'pos': pos, 'sku': g(i_sku).upper(), 'gtin': g(i_gtin), 'qtd': q, 'ar': m.group(1) if m else g(i_ar), 'produto': g(i_prod)})
    return out


def ler_enderecos(caminho: Path) -> list[dict]:
    """Exportação de Cadastros › Endereços de estoque (Endereço; Tipo; Armazém; Status; Bloco; Rua; Prédio; Andar; Apartamento; …;
    Permite separação; SKUs alocados; Unidades alocadas; Criado por…). Devolve só o endereço e as características dele:
    as colunas de quem criou / imprimiu / alterou (nomes de pessoas) não saem daqui."""
    tab = ler_tabela(caminho)
    if not tab:
        raise ValueError('arquivo vazio')
    cab = [sem_acento(c) for c in tab[0]]
    def col(nome):
        return cab.index(nome) if nome in cab else -1
    C = {'endereco': col('endereco'), 'tipo': col('tipo'), 'armazem': col('armazem'), 'status': col('status'), 'bloco': col('bloco'),
         'rua': col('rua'), 'predio': col('predio'), 'andar': col('andar'), 'apto': col('apartamento'), 'permite_sep': col('permite separacao'),
         'skus': col('skus alocados'), 'unidades': col('unidades alocadas')}
    if C['endereco'] < 0 or C['status'] < 0:
        raise ValueError(f'não é a exportação de Endereços de estoque (colunas: {", ".join(tab[0][:6])}…)')
    out = []
    for l in tab[1:]:
        g = lambda i: str(l[i]).strip() if 0 <= i < len(l) else ''
        if not g(C['endereco']):
            continue
        out.append({k: g(i) for k, i in C.items()})
    return out


def eh_enderecos(caminho: Path) -> bool:
    try:
        cab = [sem_acento(c) for c in (ler_tabela(caminho) or [[]])[0]]
    except Exception:
        return False
    return 'endereco' in cab and 'status' in cab and 'permite separacao' in cab


def ler_vendas(caminho: Path) -> list[dict]:
    """Relatório "Vendas por variação" (EAN; SKU; Produto; Quantidade vendida; Pedidos), mês e ano, só cross → linhas da carga de vendas do portal."""
    tab = ler_tabela(caminho)
    if not tab:
        raise ValueError('arquivo vazio')
    cab = [sem_acento(c) for c in tab[0]]
    def col(*nomes):
        return next((i for i, c in enumerate(cab) if c in nomes), -1)
    i_sku, i_q, i_ean, i_prod, i_ped = col('sku'), col('quantidade vendida'), col('ean', 'gtin'), col('produto'), col('pedidos')
    if min(i_sku, i_q) < 0:
        raise ValueError(f'não é o "Vendas por variação" (colunas: {", ".join(tab[0][:6])})')
    def num(v):
        t = str(v or '').strip().replace('.', '').replace(',', '.')
        try:
            return float(t)
        except ValueError:
            return 0.0
    out = []
    for l in tab[1:]:
        g = lambda i: str(l[i]).strip() if 0 <= i < len(l) else ''
        sku, q = g(i_sku).upper(), num(g(i_q))
        if sku and q > 0:
            out.append({'sku': sku, 'ean': g(i_ean), 'produto': g(i_prod), 'qtd': q, 'pedidos': num(g(i_ped))})
    return out


def eh_vendas(caminho: Path) -> bool:
    try:
        cab = [sem_acento(c) for c in ler_tabela(caminho)[0]]
        return 'quantidade vendida' in cab and 'sku' in cab
    except Exception:
        return False


def eh_estoque(caminho: Path) -> bool:
    try:
        cab = [sem_acento(c) for c in ler_tabela(caminho)[0]]
        return 'quantidade alocada' in cab and 'posicao' in cab
    except Exception:
        return False
