"""Robô de navegador do Seenc: faz na tela o mesmo que a pessoa faz à mão, em ritmo humano.

Para cada usuário × ação (um de cada vez, como na gravação de passos de 26/11):
  Ações de usuários → Usuário, Ação, Período (pronto) → Filtrar → Exportar planilha → "Todos os registros"
  → Exportar todos os registros → Minhas atividades → espera a atividade nova ficar Concluída → Baixar arquivo.
Os cartões de Minhas atividades não dizem de qual usuário é cada exportação; por isso o robô pede uma de cada vez
e baixa a de cima assim que o total de atividades sobe. Não chama nenhum endpoint interno do Seenc.
"""
from __future__ import annotations

import json
import random
import hashlib
import re
import time
from pathlib import Path

from playwright.sync_api import Locator, Page, TimeoutError as PwTimeout

from . import seletores as SEL


class SemExportar(Exception):
    """A tela tem linhas, mas o Seenc não oferece "Exportar planilha" para esta ação."""


class Bloqueio(Exception):
    """Algo que o robô não deve contornar (captcha, 2FA, desafio do Cloudflare, login recusado)."""


def rx(t: str) -> re.Pattern:
    return re.compile(t, re.I)


def pausa(a: float = 2.5, b: float = 5.0) -> None:
    time.sleep(random.uniform(a, b))


class Seenc:
    def __init__(self, page: Page, saida: Path, log):
        self.p, self.saida, self.log = page, saida, log
        self.ja_baixados: set[str] = set()   # impressão (sha1) dos arquivos já baixados nesta execução (descarta repetidos)
        (saida / 'erros').mkdir(parents=True, exist_ok=True)
        (saida / 'arquivos').mkdir(parents=True, exist_ok=True)

    # ---------- registro de falha: print + HTML para ajustar os seletores ----------
    def foto(self, nome: str) -> None:
        base = self.saida / 'erros' / re.sub(r'[^\w.-]+', '_', nome)[:80]
        try:
            self.p.screenshot(path=f'{base}.png', full_page=True)
            Path(f'{base}.html').write_text(self.p.content(), encoding='utf-8')
        except Exception:   # a foto não pode derrubar o robô
            pass

    def checar_bloqueios(self) -> None:
        t = (self.p.title() or '').lower()
        if 'just a moment' in t or 'attention required' in t or self.p.locator('iframe[src*="challenges.cloudflare"]').count():
            raise Bloqueio('O Cloudflare do Seenc pediu verificação (IP de datacenter). Não vamos contornar: usar a VM no Brasil (plano B).')
        if self.p.locator('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], .g-recaptcha, .h-captcha').count():
            raise Bloqueio('O login do Seenc tem captcha. Não vamos contornar: a nuvem não serve, precisa de um computador com login manual.')

    # ---------- login ----------
    def login(self, url: str, usuario: str, senha: str) -> None:
        usuario, senha = (usuario or '').strip(), (senha or '').strip('\r\n')   # Secret colado com quebra de linha no fim
        if not usuario or not senha:
            raise Bloqueio('Faltam SEENC_USUARIO e/ou SEENC_SENHA nos Secrets do GitHub')
        self.p.goto(url, wait_until='domcontentloaded')
        self.p.wait_for_load_state('networkidle')
        self.checar_bloqueios()
        senha_in = self.p.locator('input[type="password"]').first
        if not senha_in.count():
            self.log('Tela de login não apareceu (sessão já aberta?). Seguindo.')
            return
        # campo de usuário: o 1º campo de texto/e-mail visível da tela de login (não depende do rótulo)
        user_in = None
        for c in self.p.locator('input:not([type="password"]):not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"])').all():
            if c.is_visible() and c.is_editable():
                user_in = c
                break
        if user_in is None:
            self.foto('login_sem_campo_usuario')
            raise Bloqueio('Não achei o campo de usuário na tela de login. Veja saida/erros/login_sem_campo_usuario.png')
        user_in.click()
        user_in.fill('')
        user_in.type(usuario, delay=40)      # digita como pessoa (alguns formulários ignoram o fill)
        pausa(0.5, 1.2)
        senha_in.click()
        senha_in.fill('')
        senha_in.type(senha, delay=40)
        pausa(0.5, 1.2)
        url_antes = self.p.url
        bt = self._visivel(self.p.get_by_role('button', name=rx(SEL.LOGIN_BOTAO))) or self._visivel(self.p.locator('button[type="submit"]'))
        bt.click() if bt else senha_in.press('Enter')
        # o Seenc troca de tela sem recarregar: espera até 30 s o campo de senha sumir ou o endereço mudar
        fim = time.time() + 30
        while time.time() < fim:
            pw = self.p.locator('input[type="password"]')
            if self.p.url != url_antes or not pw.count() or not pw.first.is_visible():
                break
            time.sleep(1)
        try:
            self.p.wait_for_load_state('networkidle', timeout=15000)
        except PwTimeout:
            pass
        self.checar_bloqueios()
        if self.p.get_by_text(rx(r'c[oó]digo de verifica|autentica[cç][aã]o em duas|token enviado')).count():
            raise Bloqueio('O login do Seenc pediu 2FA. Não vamos contornar.')
        pw = self.p.locator('input[type="password"]')
        if pw.count() and pw.first.is_visible():
            self.foto('login_recusado')
            aviso = ''
            for loc in (self.p.get_by_role('alert'), self.p.locator('.MuiFormHelperText-root, .Mui-error, [class*="error"], [class*="Error"]')):
                txt = ' '.join(t.strip() for t in loc.all_inner_texts() if t.strip())
                if txt:
                    aviso = txt[:200]
                    break
            raise Bloqueio('O Seenc não aceitou o login' + (f': "{aviso}"' if aviso else ' (nenhuma mensagem na tela)') +
                           f'. Usuário usado: {len(usuario)} caracteres, senha: {len(senha)} caracteres. Veja saida/erros/login_recusado.png')
        self.log('Login ok.')

    # ---------- campos da tela (Material UI) ----------
    def _visivel(self, loc: Locator) -> Locator | None:
        for i in range(min(loc.count(), 10)):
            if loc.nth(i).is_visible():
                return loc.nth(i)
        return None

    def _campo(self, rotulo: str) -> Locator | None:
        """Campo de filtro do Seenc: o rótulo é uma etiqueta dentro do campo ("Ação:", "Período:"), não um <label>."""
        # aceita "* Mês:" (campo obrigatório) e etiquetas em span, p, label…
        # (o "*" vem num span próprio dentro da etiqueta: <span><span>*</span>Mês:</span>)
        xp = f'xpath=//*[self::span or self::label or self::p][normalize-space(translate(., "*", ""))="{rotulo}:"]/ancestor::div[.//input][1]//input'
        return (self._visivel(self.p.locator(xp)) or self._visivel(self.p.get_by_label(rotulo, exact=True))
                or self._visivel(self.p.get_by_role('combobox', name=rotulo)) or self._visivel(self.p.get_by_placeholder(rotulo, exact=True)))

    def _clicar(self, loc: Locator) -> None:
        """Clique que não esbarra nas etiquetas flutuantes do Seenc (tooltip "Usuário" fica em cima do meio da opção da lista).

        Tira o mouse de cima dos campos, clica perto da borda esquerda e, se algo ainda estiver na frente, manda o clique direto no elemento.
        """
        try:
            self.p.mouse.move(2, 2)
        except Exception:
            pass
        try:
            box = loc.bounding_box(timeout=5000)
            if box:
                loc.click(position={'x': min(14, box['width'] / 2), 'y': box['height'] / 2}, timeout=6000)
            else:
                loc.click(timeout=6000)
        except PwTimeout:
            loc.dispatch_event('click')

    @staticmethod
    def _valor(campo: Locator) -> str:
        try:
            return (campo.input_value() or '').strip()
        except Exception:   # não é <input>: usa o texto
            return (campo.inner_text() or '').strip()

    def _opcao(self, valor: str) -> Locator | None:
        """Item da lista que abriu (Autocomplete e Select do Material UI usam role=option; menus, menuitem)."""
        exato = re.compile(r'^\W*' + re.escape(valor) + r'\W*$', re.I)
        for role in ('option', 'menuitem'):
            o = self._visivel(self.p.get_by_role(role, name=exato))
            if o:
                return o
        return self._visivel(self.p.get_by_text(valor, exact=True))

    def escolher_usuario(self, nome: str) -> None:
        """Autocomplete "Usuário": limpa, digita o nome e escolhe na lista. O campo vem preenchido com o último usado."""
        campo = self._campo(SEL.ROTULO_USUARIO)
        if not campo:
            raise RuntimeError(f'Não achei o campo "{SEL.ROTULO_USUARIO}"')
        if self._valor(campo).lower() == nome.lower():
            return
        campo.click()
        campo.press('Control+A')
        campo.press('Backspace')
        campo.type(nome, delay=60)
        pausa(1.0, 1.8)
        op = self._opcao(nome)
        if not op:
            raise RuntimeError(f'"{nome}" não apareceu na lista de Usuário (o nome tem de ser igual ao do Seenc)')
        self._clicar(op)

    def escolher_acao(self, acao: str) -> None:
        """Select "Ação": abre a lista e escolhe."""
        campo = self._campo(SEL.ROTULO_ACAO)
        if not campo:
            raise RuntimeError(f'Não achei o campo "{SEL.ROTULO_ACAO}"')
        if self._valor(campo).lower() == acao.lower():
            return
        self._clicar(campo)
        pausa(0.6, 1.2)
        op = self._opcao(acao)
        if not op:
            self.p.keyboard.press('Escape')
            raise RuntimeError(f'"{acao}" não está na lista de Ação')
        self._clicar(op)

    def escolher_periodo(self, periodo: str) -> None:
        """Campo "Período" (só leitura): abre o painel, clica no período pronto e em Confirmar."""
        texto = SEL.PERIODOS[periodo]
        campo = self._campo(SEL.ROTULO_PERIODO)
        if not campo:
            raise RuntimeError(f'Não achei o campo "{SEL.ROTULO_PERIODO}"')
        self._clicar(campo)
        pausa(0.6, 1.2)
        bt = self._visivel(self.p.get_by_role('button', name=re.compile(r'^\W*' + re.escape(texto) + r'\W*$', re.I)))
        if not bt:
            raise RuntimeError(f'O painel de Período não mostrou "{texto}"')
        self._clicar(bt)
        pausa(0.4, 0.9)
        ok = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_CONFIRMAR_PERIODO)))
        if ok:
            self._clicar(ok)

    # ---------- pedir o relatório ----------
    def solicitar(self, url_acoes: str, usuario: str, acao: str, periodo: str) -> str:
        """Filtra e pede a exportação de todos os registros. Devolve 'pedido' ou 'vazio' (sem registros no período)."""
        # já está na tela? só troca os filtros (sem recarregar: ~5 s a menos por pedido)
        if self.p.url.split('?')[0].rstrip('/') != url_acoes.split('?')[0].rstrip('/') or self.p.get_by_role('dialog').count():
            self.p.goto(url_acoes, wait_until='domcontentloaded')
            self._esperar_rede()
            self.checar_bloqueios()
        for etapa, fazer in (('Usuário', lambda: self.escolher_usuario(usuario)), ('Ação', lambda: self.escolher_acao(acao)),
                             ('Período', lambda: self.escolher_periodo(periodo))):
            try:
                fazer()
            except Exception as e:
                raise RuntimeError(f'[{etapa}] {str(e).splitlines()[0]}') from None
            pausa(0.8, 1.6)
        bt = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_FILTRAR)))
        if not bt:
            raise RuntimeError('[Filtrar] botão não encontrado')
        self._clicar(bt)
        time.sleep(1)
        self._esperar_rede()
        exportar = self.p.get_by_role('button', name=rx(SEL.BOTAO_EXPORTAR)).first
        fim, vazio_seguidos, sem_botao = time.time() + 30, 0, 0
        while True:   # o Seenc só habilita "Exportar planilha" quando o filtro trouxe linhas
            carregando = self.p.locator('.MuiBackdrop-root:visible [role="progressbar"]').count()
            # em algumas ações (ex.: Movimentações) o botão some quando não há linhas, em vez de ficar desabilitado
            if not carregando and exportar.count() and exportar.is_enabled(timeout=1000):
                break
            vazio_seguidos = vazio_seguidos + 1 if (not carregando and self.p.get_by_text(rx(SEL.TEXTO_VAZIO)).count()) else 0
            if vazio_seguidos >= 3:   # 3 s seguidos sem linhas: não é o resultado antigo piscando na tela
                return 'vazio'
            # tem linhas ("1 - 5 de 5") e nenhum botão de exportar: esta ação não exporta pela tela
            m = re.search(SEL.TEXTO_TOTAL, self.p.locator('body').inner_text()) if not carregando and not exportar.count() else None
            sem_botao = sem_botao + 1 if (m and int(m.group(1)) > 0) else 0
            if sem_botao >= 4:
                raise SemExportar('o Seenc mostra as linhas, mas não tem o botão "Exportar planilha" nesta ação')
            if time.time() > fim:
                raise RuntimeError('O filtro não terminou em 30 s (nem linhas, nem "nenhuma … encontrada")')
            time.sleep(1)
        pausa(0.8, 1.5)
        self._clicar(exportar)
        pausa(0.8, 1.5)
        dlg = self.p.get_by_role('dialog')
        todos = dlg.get_by_label(rx(SEL.OPCAO_TODOS))
        self._clicar(todos.first if todos.count() else dlg.get_by_text(rx(SEL.OPCAO_TODOS)).first)
        pausa(0.5, 1.0)
        self._clicar(dlg.get_by_role('button', name=rx(SEL.BOTAO_EXPORTAR_TODOS)).first)
        try:
            self.p.get_by_text(rx(SEL.TEXTO_SUCESSO)).first.wait_for(timeout=30000)
        except PwTimeout:
            raise RuntimeError('O Seenc não confirmou a exportação ("Exportação solicitada com sucesso" não apareceu)')
        fechar = self._visivel(self.p.get_by_role('dialog').get_by_role('button', name=rx(SEL.BOTAO_FECHAR)))
        if fechar:
            self._clicar(fechar)
        return 'pedido'

    def _esperar_rede(self) -> None:
        try:
            self.p.wait_for_load_state('networkidle', timeout=30000)
        except PwTimeout:
            pass

    # ---------- Minhas atividades ----------
    def abrir_atividades(self, url_ativ: str) -> None:
        if self.p.url.rstrip('/') == url_ativ.rstrip('/'):
            bt = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_ATUALIZAR)))
            if bt:
                bt.click()
                self._esperar_rede()
                pausa(1.0, 1.5)
                return
        self.p.goto(url_ativ, wait_until='domcontentloaded')
        self._esperar_rede()
        pausa(1.0, 1.5)

    def total_atividades(self, url_ativ: str) -> int:
        """Quantas atividades existem (paginação "1 - 25 de N"); a mais nova fica em cima."""
        self.abrir_atividades(url_ativ)
        m = re.search(SEL.TEXTO_TOTAL, self.p.locator('body').inner_text())
        return int(m.group(1)) if m else 0

    def baixar_novas(self, url_ativ: str, total_antes: int, qtd: int, n0: int, espera_max_s: int = 600, pasta: str = 'arquivos') -> list[Path]:
        """Baixa TODOS os cartões que surgiram em Minhas atividades desde `total_antes` (até 25), quando estiverem prontos.

        Os cartões chegam fora de ordem e às vezes atrasados (um totalizador pode aparecer no meio do detalhado), e a lista
        muda enquanto se baixa. Por isso: espera chegarem pelo menos `qtd`, todos Concluídos e a lista parar de mudar;
        baixa todos os novos (inclusive atrasados de antes) e quem decide o que é cada arquivo é o CONTEÚDO (main.py).
        Arquivo repetido (mesmo nome) é descartado.
        """
        fim, estavel, ultimo = time.time() + espera_max_s, 0, -1
        while True:
            total = self.total_atividades(url_ativ)
            surgiram = min(max(total - total_antes, 0), 25)
            textos = [c.inner_text() for c in self._cards()[:surgiram]]
            prontos = sum(1 for t in textos if re.search(SEL.TEXTO_CONCLUIDO, t, re.I) or re.search(SEL.TEXTO_ERRO, t, re.I))
            estavel = estavel + 1 if total == ultimo else 0
            ultimo = total
            if (surgiram >= qtd and prontos == surgiram and estavel >= 1) or time.time() > fim:
                break
            time.sleep(8)
        if surgiram < qtd or prontos < surgiram:
            self.foto(f'atividades_incompletas_{n0}')
            self.log(f'⚠ {qtd} pedida(s), {surgiram} cartão(ões) novo(s), {prontos} pronto(s) em {espera_max_s // 60} min: baixo o que ficou pronto')
        baixados: list[Path] = []
        (self.saida / pasta).mkdir(parents=True, exist_ok=True)
        for k in range(surgiram):
            # a lista pode ter mudado: relê o cartão k na hora de baixar
            cards = self._cards()
            if k >= len(cards):
                break
            card = cards[k]
            txt = card.inner_text()
            if re.search(SEL.TEXTO_ERRO, txt, re.I):
                self.log(f'✗ uma exportação deu erro no Seenc: {" ".join(txt.split())[:120]}')
                continue
            bt = card.get_by_role('button', name=SEL.BOTAO_BAIXAR)
            if not (re.search(SEL.TEXTO_CONCLUIDO, txt, re.I) and bt.count() and bt.first.is_enabled()):
                continue
            with self.p.expect_download(timeout=90000) as d:
                self._clicar(bt.first)
            dl = d.value
            nome = re.sub(r'[^\w.-]+', '_', dl.suggested_filename or f'relatorio_{n0 + k}.csv')
            destino = self.saida / pasta / f'{n0 + k:03d}_{nome}'
            dl.save_as(destino)
            impressao = hashlib.sha1(destino.read_bytes()).hexdigest()   # o mesmo cartão baixado duas vezes: descarta
            if impressao in self.ja_baixados:
                destino.unlink(missing_ok=True)
                continue
            self.ja_baixados.add(impressao)
            baixados.append(destino)
            pausa(1.0, 2.0)
        return baixados

    def _cards(self) -> list[Locator]:
        """Cartões de Minhas atividades, do mais novo para o mais antigo (um por barra de progresso)."""
        barras = self.p.locator('[role="progressbar"][aria-valuenow]')
        cards = []
        for i in range(barras.count()):
            c = barras.nth(i).locator('xpath=ancestor::*[count(.//*[@role="progressbar"][@aria-valuenow]) = 1][last()]')
            if c.count():
                cards.append(c.first)
        return cards

    # ---------- totalizadores (Central de relatórios › Expedição): quem trabalhou em cada dia, de todos os usuários de uma vez ----------
    def solicitar_totalizador(self, url_exp: str, titulo: str, mes: str, ano: int) -> int:
        """Abre o cartão (ex.: "Separação por operador"), escolhe mês e ano e clica em Gerar relatório. O arquivo sai em Minhas atividades."""
        self.p.goto(url_exp, wait_until='domcontentloaded')
        self._esperar_rede()
        self.checar_bloqueios()
        bt_txt = 'contains(normalize-space(.), "Mês e ano")'
        # o cartão inteiro é um botão com o título e "Mês e ano" dentro
        bt = (self._visivel(self.p.locator(f'xpath=//button[.//*[normalize-space(.)="{titulo}"] and {bt_txt}]'))
              or self._visivel(self.p.locator(f'xpath=//*[normalize-space(.)="{titulo}"]/ancestor::*[.//button[{bt_txt}]][1]//button[{bt_txt}]')))
        if not bt:
            raise RuntimeError(f'[Totalizador] não achei o cartão "{titulo}" com o botão "Mês e ano"')
        self._clicar(bt)
        pausa(0.8, 1.4)
        for rotulo, valor in (('Mês', mes), ('Ano', str(ano))):
            campo = self._campo(rotulo)
            if not campo:
                raise RuntimeError(f'[Totalizador] não achei o campo "{rotulo}"')
            if self._valor(campo).lower() == valor.lower():
                continue
            self._clicar(campo)
            pausa(0.5, 1.0)
            op = self._opcao(valor)
            if not op:
                self.p.keyboard.press('Escape')
                raise RuntimeError(f'[Totalizador] "{valor}" não está na lista de {rotulo}')
            self._clicar(op)
            pausa(0.4, 0.8)
        cliques = 0
        for tentativa in (1, 2):   # às vezes o 1º clique em "Gerar relatório" não pega (a janela fica aberta, sem erro)
            gerar = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_GERAR)))
            if not gerar:
                if cliques:
                    break   # a janela mudou: o pedido foi aceito
                raise RuntimeError('[Totalizador] não achei o botão "Gerar relatório"')
            try:
                gerar.click(timeout=8000)
            except PwTimeout:
                self._clicar(gerar)
            cliques += 1
            try:
                self.p.get_by_text(rx(SEL.TEXTO_SUCESSO_TOT)).first.wait_for(timeout=25000)
                break
            except PwTimeout:
                if tentativa == 2:
                    raise RuntimeError('[Totalizador] o Seenc não confirmou ("Relatório solicitado com sucesso" não apareceu)') from None
        fechar = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_FECHAR)))
        if fechar:
            self._clicar(fechar)
        return cliques

    def acoes_do_seenc(self) -> list[str]:
        """Opções do campo Ação (na tela já aberta)."""
        campo = self._campo(SEL.ROTULO_ACAO)
        if not campo:
            return []
        campo.click()
        pausa(0.8, 1.2)
        # a lista que acabou de abrir é a última visível (o Material UI cria o popup no fim da página)
        caixas = [c for c in self.p.get_by_role('listbox').all() if c.is_visible()]
        fonte = caixas[-1] if caixas else self.p
        nomes = [' '.join(t.split()) for t in fonte.get_by_role('option').all_inner_texts() if t.strip()]
        self.p.keyboard.press('Escape')
        return nomes

    def usuarios_do_seenc(self, url_acoes: str) -> list[str]:
        """Nomes que a lista do campo Usuário oferece (para avisar de gente nova que não está no usuarios.csv)."""
        self.p.goto(url_acoes, wait_until='domcontentloaded')
        self._esperar_rede()
        campo = self._campo(SEL.ROTULO_USUARIO)
        if not campo:
            return []
        campo.click()
        campo.press('Control+A')
        campo.press('Backspace')
        pausa(1.0, 1.5)
        nomes: list[str] = []
        lista = self.p.get_by_role('listbox')
        for _ in range(60):   # a lista do Material UI carrega conforme rola
            for t in self.p.get_by_role('option').all_inner_texts():
                t = ' '.join(t.split())
                if t and t not in nomes:
                    nomes.append(t)
            if not lista.count():
                break
            antes = len(nomes)
            lista.first.evaluate('e => e.scrollBy(0, 400)')
            pausa(0.3, 0.5)
            if len(nomes) == antes and lista.first.evaluate('e => e.scrollTop + e.clientHeight >= e.scrollHeight - 2'):
                break
        self.p.keyboard.press('Escape')
        return nomes

    # ---------- diagnóstico: fotografa as telas para ajustar os seletores ----------
    def diagnostico(self, urls: dict[str, str]) -> None:
        pasta = self.saida / 'diagnostico'
        pasta.mkdir(parents=True, exist_ok=True)
        for nome, url in urls.items():
            if not url:
                continue
            self.p.goto(url, wait_until='domcontentloaded')
            try:
                self.p.wait_for_load_state('networkidle', timeout=30000)
            except PwTimeout:
                pass
            pausa(2, 3)
            self.p.screenshot(path=str(pasta / f'{nome}.png'), full_page=True)
            (pasta / f'{nome}.html').write_text(self.p.content(), encoding='utf-8')
            controles = self.p.evaluate("""() => [...document.querySelectorAll('input,select,button,textarea,[role=combobox],[role=button],a,label')]
              .filter(e => e.offsetParent !== null).slice(0, 400).map(e => ({ tag:e.tagName, tipo:e.type || null, id:e.id || null, nome:e.name || null,
                classe:String(e.className || '').slice(0, 80), role:e.getAttribute('role'), aria:e.getAttribute('aria-label'), placeholder:e.getAttribute('placeholder'),
                texto:(e.innerText || e.value || '').trim().slice(0, 80), href:e.tagName === 'A' ? (e.getAttribute('href') || '').slice(0, 120) : null,
                opcoes:e.tagName === 'SELECT' ? [...e.options].slice(0, 200).map(o => o.text.trim()) : null }))""")
            (pasta / f'{nome}_controles.json').write_text(json.dumps(controles, ensure_ascii=False, indent=1), encoding='utf-8')
            self.log(f'Diagnóstico: {nome} → {len(controles)} controles visíveis')
