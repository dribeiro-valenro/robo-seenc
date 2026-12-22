"""Sobe as linhas lidas para a Central de Operações (mesma carga da tela Indicadores › Dados do Seenc).

A API grava por chave: subir o mesmo período de novo atualiza as linhas, não duplica.
Autenticação: segredo do robô (OPERACOES_ROBO_SECRET no Supabase = PORTAL_ROBO_SECRET no GitHub).
"""
from __future__ import annotations

import time

import requests

LOTE = 1000


class ErroPortal(Exception):
    pass


class Portal:
    def __init__(self, url: str, segredo: str, chave_publica: str = ''):
        if not url or not segredo:
            raise ErroPortal('Faltam PORTAL_API_URL e/ou PORTAL_ROBO_SECRET nos Secrets do GitHub')
        self.url = url.rstrip('/')
        self.s = requests.Session()
        self.s.headers.update({'x-robo-secret': segredo.strip(), 'content-type': 'application/json'})
        if chave_publica:   # o gateway do Supabase pede a chave pública (anon/publishable) em toda chamada
            self.s.headers.update({'apikey': chave_publica, 'authorization': f'Bearer {chave_publica}'})

    def _post(self, rota: str, corpo: dict) -> dict:
        for tentativa in range(4):
            try:
                r = self.s.post(f'{self.url}{rota}', json=corpo, timeout=120)
            except requests.RequestException as e:
                erro = str(e)
            else:
                if r.ok:
                    return r.json()
                erro = f'HTTP {r.status_code}: {r.text[:300]}'
                if r.status_code < 500 and r.status_code != 429:
                    raise ErroPortal(f'{rota} → {erro}')
            time.sleep(5 * (tentativa + 1))
        raise ErroPortal(f'{rota} → {erro}')

    def carregar(self, tipo: str, loja: str, periodo_ini: str, periodo_fim: str, arquivo: str, linhas: list[dict]) -> dict:
        c = self._post('/robo/seenc/carga', {'tipo': tipo, 'cnpj_id': loja, 'periodo_ini': periodo_ini, 'periodo_fim': periodo_fim,
                                             'arquivo': arquivo[:200], 'linhas': len(linhas)})
        tot = {'novas': 0, 'atualizadas': 0, 'iguais': 0}
        for i in range(0, len(linhas), LOTE):
            r = self._post('/robo/seenc/carga/linhas', {'carga_id': c['id'], 'linhas': linhas[i:i + LOTE]})
            for k in tot:
                tot[k] += int(r.get(k, 0))
        self._post('/robo/seenc/carga/fim', {'carga_id': c['id']})
        return {'carga_id': c['id'], **tot}

    def carregar_estoque(self, loja: str, arquivo: str, linhas: list[dict]) -> dict:
        """Substitui o estoque por endereço da loja (mesma carga do botão "Estoque do Seenc"): partes de 5.000 linhas, a última fecha."""
        sync_id, n = 0, 0
        for i in range(0, len(linhas), 5000):
            fim = i + 5000 >= len(linhas)
            r = self._post('/robo/estoque/arquivo', {'cnpj_id': loja, 'sync_id': sync_id or None, 'arquivo': arquivo[:120],
                                                     'linhas': linhas[i:i + 5000], 'fim': fim})
            sync_id, n = r['sync_id'], n + int(r.get('gravadas', 0))
        return {'sync_id': sync_id, 'gravadas': n}

    def carregar_vendas(self, loja: str, mes: str, dias: int, arquivo: str, linhas: list[dict]) -> dict:
        """Substitui as vendas do mês (AAAA-MM) da loja (mesma carga do botão "Vendas do Seenc"): a 1ª parte apaga o mês, as seguintes somam."""
        n, partes = 0, max(1, (len(linhas) + 4999) // 5000)
        for k in range(partes):
            r = self._post('/robo/vendas/arquivo', {'cnpj_id': loja, 'mes': mes, 'dias': dias, 'arquivo': arquivo[:120],
                                                    'linhas': linhas[k * 5000:(k + 1) * 5000], 'inicio': k == 0, 'fim': k == partes - 1})
            n += int(r.get('gravadas', 0))
        return {'gravadas': n}

    def carregar_enderecos(self, loja: str, arquivo: str, linhas: list[dict]) -> dict:
        """Substitui os endereços cadastrados da loja (mesma carga do botão "⇪ Endereços do Seenc" da Gestão - Estoque)."""
        return self._post('/robo/enderecos/arquivo', {'cnpj_id': loja, 'arquivo': arquivo[:150], 'linhas': linhas})
