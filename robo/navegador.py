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


def normal(t: str) -> str:
    """Sem acento, minúsculo e com um espaço só (para comparar nomes)."""
    import unicodedata
    t = unicodedata.normalize('NFKD', str(t or '')).encode('ascii', 'ignore').decode()
    return ' '.join(t.lower().split())


class DivergeTotalizador(RuntimeError):
    """O totalizador do Seenc diz que a pessoa tem registro no período, mas o filtro de Ações de usuários voltou vazio."""


class UsuarioAusente(Exception):
    """O nome não aparece na lista de Usuário do Seenc (conta apagada ou nome diferente)."""


class SemExportar(Exception):
    """A tela tem linhas, mas o Seenc não oferece "Exportar planilha" para esta ação."""


class Bloqueio(Exception):
    """Algo que o robô não deve contornar (captcha, 2FA, desafio do Cloudflare, login recusado)."""


class LoginRecusado(Bloqueio):
    """A tela de login continuou lá sem aceitar. Ainda é um Bloqueio (para tudo como antes), mas o login() tenta uma vez mais antes."""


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
        """Entra no Seenc. Se a tela de login continuar lá sem aceitar (aconteceu na Digos em 18/12: o Seenc demorou e voltou ao normal
        na rodada seguinte), espera 1 minuto e tenta UMA vez mais. Só uma: se a senha estiver errada de verdade, várias tentativas seguidas
        podem bloquear o usuário. Captcha, 2FA e Cloudflare não são repetidos (param na hora)."""
        try:
            self._login(url, usuario, senha)
        except LoginRecusado as e:
            self.log(f'{e} Espero 1 min e tento o login uma última vez.')
            time.sleep(60)
            self._login(url, usuario, senha, sufixo_foto='_2')

    def _login(self, url: str, usuario: str, senha: str, sufixo_foto: str = '') -> None:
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
            self.foto('login_recusado' + sufixo_foto)
            aviso = ''
            for loc in (self.p.get_by_role('alert'), self.p.locator('.MuiFormHelperText-root, .Mui-error, [class*="error"], [class*="Error"]')):
                txt = ' '.join(t.strip() for t in loc.all_inner_texts() if t.strip())
                if txt:
                    aviso = txt[:200]
                    break
            raise LoginRecusado('O Seenc não aceitou o login' + (f': "{aviso}"' if aviso else ' (nenhuma mensagem na tela)') +
                                f'. Usuário usado: {len(usuario)} caracteres, senha: {len(senha)} caracteres. Veja saida/erros/login_recusado{sufixo_foto}.png')
        self.log('Login ok.')
        self.fechar_avisos()

    def fechar_avisos(self) -> None:
        """Fecha o aviso de novidades da versão nova do Seenc (marca "Não exibir novamente"). Nunca derruba o robô."""
        for _ in range(3):
            try:
                pausa(1.0, 2.0)
                caixa = self._visivel(self.p.get_by_role('checkbox', name=rx(SEL.TEXTO_NAO_EXIBIR)))
                rotulo = self._visivel(self.p.get_by_text(rx(SEL.TEXTO_NAO_EXIBIR)))
                titulo = self._visivel(self.p.get_by_text(rx(SEL.TEXTO_NOVIDADES)))
                if not (caixa or rotulo or titulo):
                    return
                if caixa and not caixa.is_checked():
                    caixa.check(timeout=5000)
                elif rotulo and not caixa:
                    self._clicar(rotulo)
                pausa(0.5, 1.0)
                fechar = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_FECHAR)))
                if fechar:
                    self._clicar(fechar)
                else:
                    self.p.keyboard.press('Escape')
                self.log('· aviso de novidades do Seenc fechado ("Não exibir novamente" marcado)')
                pausa(1.0, 1.5)
            except Exception as e:   # o aviso é cosmético: se não der para fechar, segue e registra
                self.foto('aviso_novidades')
                self.log(f'· não consegui fechar o aviso de novidades ({str(e).splitlines()[0][:100]}): sigo assim mesmo')
                return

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
        """Item da lista que abriu (Autocomplete e Select do Material UI usam role=option; menus, menuitem).
        Procura SÓ dentro da lista aberta: antes, o texto solto "Expedição" casava com o menu lateral do Seenc."""
        exato = re.compile(r'^\W*' + re.escape(valor) + r'\W*$', re.I)
        for role in ('option', 'menuitem'):
            o = self._visivel(self.p.get_by_role(role, name=exato))
            if o:
                return o
        lista = self.p.locator('[role="listbox"], [role="presentation"] ul, .MuiAutocomplete-popper, .MuiPopover-paper, .MuiMenu-paper')
        o = self._visivel(lista.get_by_text(valor, exact=True))
        if o:
            return o
        # mesmo nome com acento/maiúscula/espaço diferente, ou nome completo que começa igual (ex.: "Matheus Queiroz" → "Matheus Queiroz Silva")
        alvo = normal(valor)
        ops = self.p.get_by_role('option')
        cand = []
        for i in range(min(ops.count(), 60)):
            el = ops.nth(i)
            try:
                if not el.is_visible():
                    continue
                t = normal(el.inner_text())
            except Exception:
                continue
            if t == alvo:
                return el
            if t.startswith(alvo + ' ') or alvo.startswith(t + ' '):
                cand.append(el)
        return cand[0] if len(cand) == 1 else None

    def _opcoes_visiveis(self) -> list[str]:
        ops, out = self.p.get_by_role('option'), []
        for i in range(min(ops.count(), 30)):
            try:
                if ops.nth(i).is_visible():
                    out.append(ops.nth(i).inner_text().strip())
            except Exception:
                pass
        return out

    def escolher_usuario(self, nome: str) -> None:
        """Autocomplete "Usuário": limpa, digita o nome e escolhe na lista. O campo vem preenchido com o último usado.
        Confere no fim se o campo ficou com o nome certo (senão o filtro roda para a pessoa errada)."""
        campo = self._campo(SEL.ROTULO_USUARIO)
        if not campo:
            raise RuntimeError(f'Não achei o campo "{SEL.ROTULO_USUARIO}"')
        if normal(self._valor(campo)) == normal(nome):
            return
        op = None
        for tentativa, texto in enumerate((nome, nome.split()[0] if ' ' in nome else None)):
            if not texto:
                continue
            campo.click()
            campo.press('Control+A')
            campo.press('Backspace')
            campo.type(texto, delay=60)
            pausa(1.2, 2.0)
            op = self._opcao(nome)
            if op:
                break
        if not op:
            vistos = self._opcoes_visiveis()
            if getattr(self, '_fotos_ausente', 0) < 3:   # até 3 prints por loja, para ver como o nome aparece no Seenc
                self._fotos_ausente = getattr(self, '_fotos_ausente', 0) + 1
                self.foto(f'usuario_ausente_{nome}')
            self.p.keyboard.press('Escape')
            raise UsuarioAusente(f'"{nome}" não apareceu na lista de Usuário do Seenc'
                                 + (f' (a lista mostrou: {", ".join(vistos[:8])})' if vistos else ' (a lista ficou vazia)'))
        self._clicar(op)
        pausa(0.4, 0.8)
        v = self._valor(campo)
        if not (normal(v) == normal(nome) or normal(v).startswith(normal(nome) + ' ')):
            self.foto(f'usuario_errado_{nome}')
            raise RuntimeError(f'O campo Usuário ficou "{v}" em vez de "{nome}"')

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

    # ---------- período personalizado (calendário do painel de Período) ----------
    def _meses_visiveis(self) -> list[tuple[float, int, int, Locator]]:
        """Rótulos "Setembro 2026" / "Outubro 2026" do calendário aberto, da esquerda para a direita: (x, ano, mês, rótulo)."""
        nomes = '|'.join(SEL.MESES_CALENDARIO)
        loc = self.p.get_by_text(re.compile(rf'^\s*({nomes})\s+(\d{{4}})\s*$', re.I))
        out = []
        for i in range(min(loc.count(), 8)):
            el = loc.nth(i)
            if not el.is_visible():
                continue
            m = re.match(rf'^\s*({nomes})\s+(\d{{4}})', el.inner_text().strip(), re.I)
            box = el.bounding_box()
            if m and box:
                mes = [x.lower() for x in SEL.MESES_CALENDARIO].index(m.group(1).lower()) + 1
                out.append((box['x'], int(m.group(2)), mes, el))
        return sorted(out, key=lambda t: t[0])

    def _painel_calendario(self, rotulo: Locator) -> Locator:
        """O painel aberto: o primeiro ancestral do rótulo do mês que também tem o botão Confirmar."""
        return rotulo.locator('xpath=ancestor::*[.//button[contains(normalize-space(.), "Confirmar")]][1]')

    def _seta(self, painel: Locator, lado: str) -> Locator | None:
        """Setas ‹ › do calendário: botões sem texto; a da esquerda volta um mês, a da direita avança."""
        bts = painel.locator('button')
        cand = []
        for i in range(min(bts.count(), 80)):
            b = bts.nth(i)
            try:
                if not b.is_visible() or (b.inner_text() or '').strip():
                    continue
                box = b.bounding_box()
                if box and box['width'] < 70:
                    cand.append((box['x'], b))
            except Exception:
                continue
        # só as setas que ficam na altura dos rótulos dos meses
        meses = self._meses_visiveis()
        if meses:
            y0 = meses[0][3].bounding_box()['y']
            cand = [(x, b) for x, b in cand if abs((b.bounding_box() or {'y': -999})['y'] - y0) < 40]
        if not cand:
            return None
        cand.sort(key=lambda t: t[0])
        return cand[0][1] if lado == 'ant' else cand[-1][1]

    def _clicar_dia(self, painel: Locator, dia: int, coluna: int) -> None:
        """Clica no número do dia no mês da esquerda (coluna 0) ou da direita (coluna 1). O calendário não mostra dias de outros meses."""
        meses = self._meses_visiveis()
        meio = (meses[0][0] + meses[1][0]) / 2 + 40 if len(meses) > 1 else None
        loc = painel.locator(f'xpath=.//*[normalize-space(text())="{dia}"]')
        alvo = []
        for i in range(min(loc.count(), 20)):
            el = loc.nth(i)
            try:
                box = el.bounding_box() if el.is_visible() else None
            except Exception:
                box = None
            if box and box['width'] < 70:
                alvo.append((box['x'], el))
        alvo.sort(key=lambda t: t[0])
        if meio is not None:
            alvo = [t for t in alvo if (t[0] < meio) == (coluna == 0)]
        if not alvo:
            raise RuntimeError(f'Não achei o dia {dia} no calendário')
        el = alvo[0][1]
        try:
            self.p.mouse.move(2, 2)
            el.click(timeout=6000)
        except Exception:
            el.dispatch_event('click')
        pausa(0.4, 0.9)

    def escolher_datas(self, ini: str, fim: str) -> None:
        """Período personalizado: abre o painel, anda com as setas até o mês do início, clica no dia inicial e no final e confirma.
        ini/fim em aaaa-mm-dd (o robô pede um mês de cada vez, então os dois dias ficam no mesmo mês ou no mês ao lado)."""
        (ai, mi, di), (af, mf, df) = (tuple(int(x) for x in ini.split('-')), tuple(int(x) for x in fim.split('-')))
        campo = self._campo(SEL.ROTULO_PERIODO)
        if not campo:
            raise RuntimeError(f'Não achei o campo "{SEL.ROTULO_PERIODO}"')
        self._clicar(campo)
        pausa(0.6, 1.2)
        meses = self._meses_visiveis()
        if not meses:
            self.foto('calendario_sem_mes')
            raise RuntimeError('O painel de Período não mostrou o calendário (rótulo "Mês aaaa")')
        painel = self._painel_calendario(meses[0][3])
        for _ in range(60):   # anda até o mês do início ficar à esquerda
            _, a, m, _r = self._meses_visiveis()[0]
            dif = (ai * 12 + mi) - (a * 12 + m)
            if dif == 0:
                break
            seta = self._seta(painel, 'ant' if dif < 0 else 'prox')
            if not seta:
                self.foto('calendario_sem_seta')
                raise RuntimeError('Não achei as setas ‹ › do calendário')
            self._clicar(seta)
            pausa(0.3, 0.6)
        else:
            raise RuntimeError(f'O calendário não chegou em {SEL.MESES_CALENDARIO[mi - 1]} {ai}')
        self._clicar_dia(painel, di, 0)
        col = (af * 12 + mf) - (ai * 12 + mi)
        if col > 1:
            raise RuntimeError('Período personalizado maior que 2 meses num pedido só (o robô divide por mês)')
        self._clicar_dia(painel, df, col)
        if not getattr(self, '_foto_cal', False):   # 1 foto por execução com o calendário aberto (para conferir a tela real)
            self._foto_cal = True
            self.foto(f'calendario_{ini}_{fim}')
        ok = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_CONFIRMAR_PERIODO)))
        if not ok:
            raise RuntimeError('Não achei o botão Confirmar do período')
        self._clicar(ok)
        pausa(0.5, 1.0)
        # confere o que ficou no campo (ex.: "01/09/2026 - 30/09/2026")
        v, esp = self._valor(campo), (f'{di:02d}/{mi:02d}/{ai}', f'{df:02d}/{mf:02d}/{af}')
        # o Seenc troca a data de hoje por "Hoje" e a de ontem por "Ontem" (ex.: "01/12/2026 - Ontem")
        from datetime import date, datetime, timedelta
        from zoneinfo import ZoneInfo
        hoje = datetime.now(ZoneInfo('America/Sao_Paulo')).date()
        def jeitos(d: str) -> list[str]:
            x = date.fromisoformat(d)
            return [x.strftime('%d/%m/%Y')] + (['Hoje'] if x == hoje else []) + (['Ontem'] if x == hoje - timedelta(days=1) else [])
        tem = lambda d: any(j.lower() in v.lower() for j in jeitos(d))
        if not (tem(ini) and tem(fim)):
            self.foto('calendario_valor')
            raise RuntimeError(f'Período no campo: "{v}" (esperado {esp[0]} a {esp[1]}; "Hoje"/"Ontem" também valem)')
        if getattr(self, '_ult_periodo_log', '') != v:
            self._ult_periodo_log = v
            self.log(f'· campo Período do Seenc: "{v}"')

    def escolher_periodo(self, periodo: str) -> None:
        """Campo "Período" (só leitura): abre o painel, clica no período pronto e em Confirmar.
        "datas:aaaa-mm-dd:aaaa-mm-dd" = período personalizado pelo calendário."""
        if periodo.startswith('datas:'):
            _, a, b = periodo.split(':')
            return self.escolher_datas(a, b)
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
    def solicitar(self, url_acoes: str, usuario: str, acao: str, periodo: str, esperado: bool = False) -> str:
        """Filtra e pede a exportação de todos os registros. Devolve 'pedido' ou 'vazio' (sem registros no período).
        esperado = o totalizador mostra que a pessoa tem registro no período: aí "vazio" é suspeito (espera mais e, se continuar, é erro)."""
        # já está na tela? só troca os filtros (sem recarregar: ~5 s a menos por pedido)
        if self.p.url.split('?')[0].rstrip('/') != url_acoes.split('?')[0].rstrip('/') or self.p.get_by_role('dialog').count():
            self.p.goto(url_acoes, wait_until='domcontentloaded')
            self._esperar_rede()
            self.checar_bloqueios()
        for etapa, fazer in (('Usuário', lambda: self.escolher_usuario(usuario)), ('Ação', lambda: self.escolher_acao(acao)),
                             ('Período', lambda: self.escolher_periodo(periodo))):
            try:
                fazer()
            except UsuarioAusente:
                raise
            except Exception as e:
                raise RuntimeError(f'[{etapa}] {str(e).splitlines()[0]}') from None
            pausa(0.8, 1.6)
        bt = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_FILTRAR)))
        if not bt:
            raise RuntimeError('[Filtrar] botão não encontrado')
        self._clicar(bt)
        time.sleep(1.5)
        self._esperar_rede()
        exportar = self.p.get_by_role('button', name=rx(SEL.BOTAO_EXPORTAR)).first
        # período longo (um mês) demora mais no Seenc: "vazio" só vale depois de alguns segundos seguidos
        limiar = 15 if esperado else 5
        fim, vazio_seguidos, sem_botao = time.time() + (90 if esperado else 45), 0, 0
        while True:   # o Seenc só habilita "Exportar planilha" quando o filtro trouxe linhas
            carregando = self.p.locator('.MuiBackdrop-root:visible [role="progressbar"]').count()
            # em algumas ações (ex.: Movimentações) o botão some quando não há linhas, em vez de ficar desabilitado
            if not carregando and exportar.count() and exportar.is_enabled(timeout=1000):
                break
            if self.p.get_by_text(re.compile(r'(limite\s+de|maiores\s+do\s+que|mais\s+de)\s+\d+\s+dias', re.I)).count():   # "Não é possível filtrar datas maiores do que 180 dias."
                self.foto(f'limite_dias_{usuario}_{acao}')
                raise RuntimeError('o Seenc recusou o período: "Não é possível filtrar datas maiores do que 180 dias" (só consulta os últimos 180 dias)')
            vazio_seguidos = vazio_seguidos + 1 if (not carregando and self.p.get_by_text(rx(SEL.TEXTO_VAZIO)).count()) else 0
            if vazio_seguidos >= limiar:   # alguns segundos seguidos sem linhas: não é o resultado antigo piscando na tela
                if esperado:
                    self.foto(f'vazio_suspeito_{usuario}_{acao}')
                    campo = self._campo(SEL.ROTULO_PERIODO)
                    raise DivergeTotalizador(f'o totalizador do Seenc mostra registros de {usuario} em {acao}, mas o filtro voltou vazio '
                                       f'(campo Período: "{self._valor(campo) if campo else "?"}")')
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
                # 21/12: o bt.click() direto esperava 20 s e derrubava o estoque quando algo cobria o botão (aviso de download, lista
                # ainda carregando). Agora: clique "seguro" e, se nem assim, recarrega a página de Minhas atividades.
                try:
                    self._clicar(bt)
                    self._esperar_rede()
                    pausa(1.0, 1.5)
                    return
                except Exception as e:
                    self.log(f'· "Atualizar" de Minhas atividades não respondeu ({str(e).splitlines()[0][:80]}): recarrego a página')
        self.p.goto(url_ativ, wait_until='domcontentloaded')
        self._esperar_rede()
        pausa(1.0, 1.5)

    def total_atividades(self, url_ativ: str) -> int:
        """Quantas atividades existem (paginação "1 - 25 de N"); a mais nova fica em cima."""
        self.abrir_atividades(url_ativ)
        m = re.search(SEL.TEXTO_TOTAL, self.p.locator('body').inner_text())
        return int(m.group(1)) if m else 0

    def iniciar_contagem(self, url_ativ: str) -> None:
        """Marca quantos cartões existiam antes de pedir qualquer coisa nesta loja."""
        self.base = self.total_atividades(url_ativ)
        self.esperados = 0          # quantas exportações já pedimos (cada uma vira um cartão, às vezes bem depois)
        self.ja_seq: set[int] = set()

    def baixar_novas(self, url_ativ: str, n0: int, espera_max_s: int = 600, pasta: str = 'arquivos') -> list[Path]:
        """Baixa os cartões que surgiram desde iniciar_contagem e ainda não foram baixados.

        O Seenc só cria o cartão quando começa a processar a exportação (fila): uma exportação pesada pedida antes pode
        aparecer depois das leves. Por isso cada cartão é identificado pela ordem de chegada (nº = total - posição na lista)
        e o robô só para de esperar quando chegaram cartões para TODOS os pedidos feitos até aqui, estão todos prontos
        e a lista parou de mudar. O que é cada arquivo quem decide é o conteúdo (main.py); repetido é descartado.
        """
        fim, estavel, ultimo = time.time() + espera_max_s, 0, -1
        while True:
            total = self.total_atividades(url_ativ)
            cards = self._cards()
            pend = [n for n in range(total, self.base, -1) if n not in self.ja_seq and total - n < len(cards)]
            textos = {n: cards[total - n].inner_text() for n in pend}
            prontos = sum(1 for t in textos.values() if re.search(SEL.TEXTO_CONCLUIDO, t, re.I) or re.search(SEL.TEXTO_ERRO, t, re.I))
            estavel = estavel + 1 if total == ultimo else 0
            ultimo = total
            chegaram = total - self.base >= self.esperados
            if (chegaram and prontos == len(pend) and estavel >= 2) or time.time() > fim:
                break
            time.sleep(8)
        if not chegaram or prontos < len(pend):
            self.foto(f'atividades_incompletas_{n0}')
            self.log(f'⚠ {self.esperados} exportação(ões) pedida(s), {total - self.base} cartão(ões) chegaram, '
                     f'{prontos} de {len(pend)} pronto(s) em {espera_max_s // 60} min: baixo o que ficou pronto (o resto fica para a próxima espera)')
        baixados: list[Path] = []
        (self.saida / pasta).mkdir(parents=True, exist_ok=True)
        for k, n in enumerate(pend):
            m = re.search(SEL.TEXTO_TOTAL, self.p.locator('body').inner_text())   # a lista pode ter mudado: recalcula a posição
            pos = (int(m.group(1)) if m else total) - n
            cards = self._cards()
            if pos < 0 or pos >= len(cards):
                self.log(f'· cartão nº {n} fora da primeira página de Minhas atividades: fica para depois')
                continue
            card = cards[pos]
            txt = card.inner_text()
            if re.search(SEL.TEXTO_ERRO, txt, re.I):
                self.log(f'✗ uma exportação deu erro no Seenc: {" ".join(txt.split())[:120]}')
                self.ja_seq.add(n)
                continue
            bt = card.get_by_role('button', name=SEL.BOTAO_BAIXAR)
            if not (re.search(SEL.TEXTO_CONCLUIDO, txt, re.I) and bt.count() and bt.first.is_enabled()):
                continue
            with self.p.expect_download(timeout=90000) as d:
                self._clicar(bt.first)
            dl = d.value
            nome = re.sub(r'[^\w.-]+', '_', dl.suggested_filename or f'relatorio_{n}.csv')
            destino = self.saida / pasta / f'{n0 + k:03d}_{nome}'
            dl.save_as(destino)
            self.ja_seq.add(n)
            impressao = hashlib.sha1(destino.read_bytes()).hexdigest()   # o mesmo cartão baixado duas vezes: descarta
            if impressao in self.ja_baixados:
                destino.unlink(missing_ok=True)
                continue
            self.ja_baixados.add(impressao)
            baixados.append(destino)
            pausa(1.0, 2.0)
        return baixados

    def baixar_por_texto(self, url_ativ: str, padrao: str, n0: int, pasta: str, limite: int = 4, nao: str = '') -> list[Path]:
        """Baixa os cartões já prontos (1ª página) cujo texto bate com `padrao` — ex.: um totalizador gerado mais cedo."""
        self.abrir_atividades(url_ativ)
        baixados: list[Path] = []
        (self.saida / pasta).mkdir(parents=True, exist_ok=True)
        for k, card in enumerate(self._cards()):
            if len(baixados) >= limite:
                break
            txt = card.inner_text()
            if not re.search(padrao, txt, re.I) or (nao and re.search(nao, txt, re.I)) or not re.search(SEL.TEXTO_CONCLUIDO, txt, re.I):
                continue
            bt = card.get_by_role('button', name=SEL.BOTAO_BAIXAR)
            if not (bt.count() and bt.first.is_enabled()):
                continue
            with self.p.expect_download(timeout=90000) as d:
                self._clicar(bt.first)
            dl = d.value
            destino = self.saida / pasta / f'{n0 + k:03d}_{re.sub(r"[^\w.-]+", "_", dl.suggested_filename or "relatorio.csv")}'
            dl.save_as(destino)
            impressao = hashlib.sha1(destino.read_bytes()).hexdigest()
            if impressao in self.ja_baixados:
                destino.unlink(missing_ok=True)
                continue
            self.ja_baixados.add(impressao)
            baixados.append(destino)
            pausa(1.0, 2.0)
        return baixados

    def faltando(self) -> int:
        return max(self.esperados - len(self.ja_seq), 0)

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
                    aviso = ' '.join(t.strip() for t in self.p.locator('[role="alert"], [role="status"], .MuiSnackbar-root, .MuiAlert-message').all_inner_texts() if t.strip())[:160]
                    self.p.keyboard.press('Escape')
                    raise RuntimeError('[Totalizador] o Seenc não confirmou ("Relatório solicitado com sucesso" não apareceu)'
                                       + (f'; aviso na tela: "{aviso}"' if aviso else '')) from None
        fechar = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_FECHAR)))
        if fechar:
            self._clicar(fechar)
        return cliques

    # ---------- estoque (Central de relatórios › Estoque): retrato do estoque alocado agora, por posição ----------
    def solicitar_estoque(self, url_est: str, url_central: str) -> bool:
        """Pede o relatório "Estoque alocado por variação e posição". Devolve True se o Seenc confirmou o pedido."""
        self.p.goto(url_est, wait_until='domcontentloaded')
        self._esperar_rede()
        self.checar_bloqueios()
        self.fechar_avisos()
        cartao = self._visivel(self.p.locator(f'xpath=//button[.//*[normalize-space(.)="{SEL.CARTAO_ESTOQUE}"]]'))
        if not cartao:   # o endereço da página mudou: vai pela Central de relatórios › Estoque
            self.p.goto(url_central, wait_until='domcontentloaded')
            self._esperar_rede()
            grupo = self._visivel(self.p.get_by_role('link', name=rx(r'^\W*Estoque\b'))) or self._visivel(self.p.get_by_text(rx(r'Estoque alocado por varia')))
            if not grupo:
                self.foto('estoque_sem_grupo')
                raise RuntimeError('[Estoque] não achei o grupo "Estoque" na Central de relatórios')
            self._clicar(grupo)
            self._esperar_rede()
            cartao = (self._visivel(self.p.locator(f'xpath=//button[.//*[normalize-space(.)="{SEL.CARTAO_ESTOQUE}"]]'))
                      or self._visivel(self.p.get_by_text(rx(SEL.CARTAO_ESTOQUE_RX))))
        if not cartao:
            self.foto('estoque_sem_cartao')
            raise RuntimeError(f'[Estoque] não achei o cartão "{SEL.CARTAO_ESTOQUE}"')
        self._clicar(cartao)
        pausa(0.8, 1.4)
        for tentativa in (1, 2):
            gerar = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_GERAR)))
            if not gerar:
                if tentativa == 2:
                    break
                self.foto('estoque_sem_gerar')
                raise RuntimeError('[Estoque] não achei o botão "Gerar relatório"')
            try:
                gerar.click(timeout=8000)
            except PwTimeout:
                self._clicar(gerar)
            try:
                self.p.get_by_text(rx(SEL.TEXTO_SUCESSO_TOT)).first.wait_for(timeout=25000)
                fechar = self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_FECHAR)))
                if fechar:
                    self._clicar(fechar)
                return True
            except PwTimeout:
                continue
        aviso = ' '.join(t.strip() for t in self.p.locator('[role="alert"], [role="status"], .MuiSnackbar-root, .MuiAlert-message').all_inner_texts() if t.strip())[:160]
        self.foto('estoque_sem_confirmacao')
        self.p.keyboard.press('Escape')
        self.log('· o Seenc não confirmou o pedido do estoque' + (f' (aviso: "{aviso}")' if aviso else '') + ': vou procurar um gerado há pouco em Minhas atividades')
        return False

    def baixar_estoque_recente(self, url_ativ: str, desde, espera_max_s: int = 900) -> Path | None:
        """Baixa o cartão "Estoque alocado por variação e posição" mais novo de Minhas atividades, desde que gerado a partir de `desde`
        (o título traz dd/mm/aaaa hh:mm). Espera o cartão aparecer e ficar Concluído; um cartão mais velho nunca é usado."""
        from datetime import datetime
        fim, visto = time.time() + espera_max_s, ''
        while time.time() < fim:
            self.abrir_atividades(url_ativ)
            for card in self._cards():
                txt = card.inner_text()
                if not re.search(SEL.CARTAO_ESTOQUE_RX, txt, re.I):
                    continue
                m = re.search(r'(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2})', txt)
                quando = datetime.strptime(f'{m[1]} {m[2]}', '%d/%m/%Y %H:%M') if m else None
                visto = f'{m[1]} {m[2]}' if m else '?'
                if not quando or quando < desde:
                    break   # o nosso ainda não apareceu
                if re.search(SEL.TEXTO_ERRO, txt, re.I):
                    raise RuntimeError(f'[Estoque] o Seenc marcou erro na geração: {" ".join(txt.split())[:120]}')
                bt = card.get_by_role('button', name=SEL.BOTAO_BAIXAR)
                if re.search(SEL.TEXTO_CONCLUIDO, txt, re.I) and bt.count() and bt.first.is_enabled():
                    (self.saida / 'estoque').mkdir(parents=True, exist_ok=True)
                    with self.p.expect_download(timeout=120000) as d:
                        self._clicar(bt.first)
                    destino = self.saida / 'estoque' / re.sub(r'[^\w.-]+', '_', d.value.suggested_filename or 'estoque.csv')
                    d.value.save_as(destino)
                    self.log(f'· estoque gerado às {visto} baixado: {destino.name}')
                    return destino
                break   # o nosso está gerando: espera
            time.sleep(10)
        self.foto('estoque_nao_ficou_pronto')
        self.log(f'· nenhum estoque novo ficou pronto em {espera_max_s // 60} min (o mais novo em Minhas atividades: {visto or "nenhum"})')
        return None

    # ---------- Cadastros › Endereços de estoque (22/12/2026) ----------
    def exportar_enderecos(self, url_end: str, armazem: str) -> None:
        """Abre Endereços de estoque, escolhe o armazém no diálogo e pede "Exportar todos os registros"."""
        self.p.goto(url_end, wait_until='domcontentloaded')
        self._esperar_rede()
        self.checar_bloqueios()
        self.fechar_avisos()
        dlg = self.p.get_by_role('dialog')
        exportar = self.p.get_by_role('button', name=rx(SEL.BOTAO_EXPORTAR)).first
        # 22/12: loja com UM armazém só (Cacal, D'Rosa) não mostra o diálogo: o Seenc já abre a lista desse armazém
        fim = time.time() + 15
        while time.time() < fim and not self._visivel(dlg):
            if exportar.count() and exportar.is_enabled(timeout=500):
                break
            time.sleep(0.5)
        if not self._visivel(dlg):
            if self.p.get_by_text(re.compile(r'n[aã]o possui permiss[aã]o', re.I)).count():
                self.foto('enderecos_sem_permissao')
                raise RuntimeError('[Endereços] o usuário do robô não tem permissão no Seenc para Cadastros › Endereços de estoque '
                                   '("Você não possui permissão para acessar esta página"): libere o acesso para esse usuário no Seenc')
            if not (exportar.count() and exportar.is_enabled(timeout=3000)):
                self.foto('enderecos_sem_armazem')
                raise RuntimeError('[Endereços] nem o diálogo "Selecionar Armazém" nem a lista de endereços apareceram')
            corpo = self.p.locator('body').inner_text()
            self.log(f'· sem diálogo de armazém (a loja tem um só)' + ('' if armazem.lower() in corpo.lower() else f'; não vi "{armazem}" na tela, o portal confere pelo AR dos endereços'))
            self._exportar_todos_enderecos(armazem)
            return
        # 22/12: na Cacal/D'Rosa o campo não foi achado só dentro do "dialog" (o diálogo de novidades fechado pode ficar no DOM e o
        # do armazém aparecer depois). Procura na página toda, perto do texto "Selecione o campo Armazém", por até 15 s.
        caixa = self.p.locator('xpath=//*[contains(normalize-space(.), "Selecione o campo Armaz")]/ancestor::*[.//input][1]')
        campo, fim = None, time.time() + 15
        while not campo and time.time() < fim:
            campo = (self._visivel(dlg.get_by_label(SEL.ROTULO_ARMAZEM)) or self._visivel(self.p.get_by_role('combobox', name=rx(SEL.ROTULO_ARMAZEM)))
                     or self._visivel(self.p.get_by_label(SEL.ROTULO_ARMAZEM, exact=True)) or self._visivel(self.p.get_by_placeholder(SEL.ROTULO_ARMAZEM))
                     or self._visivel(caixa.locator('input')) or self._visivel(dlg.get_by_role('combobox')) or self._visivel(dlg.locator('input')))
            if not campo:
                time.sleep(1)
        if not campo:
            self.foto('enderecos_sem_armazem')
            raise RuntimeError('[Endereços] não achei o campo "Armazém" do diálogo "Selecionar Armazém"')
        self._clicar(campo)
        pausa(0.6, 1.2)
        op = self._opcao(armazem)
        if not op:   # a lista às vezes abre só com o segundo clique ou demora a carregar
            pausa(1.0, 1.5)
            op = self._opcao(armazem)
            if not op:
                campo.press('ArrowDown')
                pausa(0.8, 1.2)
                op = self._opcao(armazem)
        if not op:
            vistos = self._opcoes_visiveis()
            self.foto('enderecos_sem_opcao')
            raise RuntimeError(f'[Endereços] o armazém "{armazem}" não está na lista' + (f' (a lista mostrou: {", ".join(vistos[:6])})' if vistos else ''))
        self._clicar(op)
        pausa(0.5, 1.0)
        sel = self._visivel(dlg.get_by_role('button', name=rx(SEL.BOTAO_SELECIONAR))) or self._visivel(self.p.get_by_role('button', name=rx(SEL.BOTAO_SELECIONAR)))
        if not sel:
            self.foto('enderecos_sem_selecionar')
            raise RuntimeError('[Endereços] não achei o botão "Selecionar"')
        self._clicar(sel)
        self._esperar_rede()
        self._exportar_todos_enderecos(armazem)

    def _exportar_todos_enderecos(self, armazem: str) -> None:
        exportar = self.p.get_by_role('button', name=rx(SEL.BOTAO_EXPORTAR)).first
        fim = time.time() + 45
        while not (exportar.count() and exportar.is_enabled(timeout=1000)):   # só habilita quando a lista do armazém carregou
            if time.time() > fim:
                self.foto('enderecos_sem_exportar')
                raise RuntimeError('[Endereços] "Exportar planilha" não habilitou em 45 s (a lista do armazém não carregou?)')
            time.sleep(1)
        m = re.search(SEL.TEXTO_TOTAL, self.p.locator('body').inner_text())
        self.log(f'· armazém {armazem}: {m.group(1) if m else "?"} endereço(s) na tela')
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
            self.foto('enderecos_sem_confirmacao')
            raise RuntimeError('[Endereços] o Seenc não confirmou a exportação ("Exportação solicitada com sucesso" não apareceu)')
        fechar = self._visivel(self.p.get_by_role('dialog').get_by_role('button', name=rx(SEL.BOTAO_FECHAR)))
        if fechar:
            self._clicar(fechar)

    def baixar_enderecos(self, url_ativ: str, n0: int, espera_max_s: int = 600) -> Path | None:
        """Espera surgir em Minhas atividades um cartão NOVO (total > n0) "Exportação de endereços de estoque", Concluído, e baixa.
        O cartão só traz a data: o que garante que é o nosso é a contagem de atividades antes do pedido."""
        fim = time.time() + espera_max_s
        while time.time() < fim:
            total = self.total_atividades(url_ativ)
            novos = self._cards()[:max(0, total - n0)]
            for card in novos:
                txt = card.inner_text()
                if not re.search(SEL.CARTAO_ENDERECOS_RX, txt, re.I):
                    continue
                if re.search(SEL.TEXTO_ERRO, txt, re.I):
                    raise RuntimeError(f'[Endereços] o Seenc marcou erro na exportação: {" ".join(txt.split())[:120]}')
                bt = card.get_by_role('button', name=SEL.BOTAO_BAIXAR)
                if re.search(SEL.TEXTO_CONCLUIDO, txt, re.I) and bt.count() and bt.first.is_enabled():
                    (self.saida / 'enderecos').mkdir(parents=True, exist_ok=True)
                    with self.p.expect_download(timeout=120000) as d:
                        self._clicar(bt.first)
                    destino = self.saida / 'enderecos' / re.sub(r'[^\w.-]+', '_', d.value.suggested_filename or 'enderecos.csv')
                    d.value.save_as(destino)
                    return destino
                break   # o nosso ainda está gerando
            time.sleep(8)
        self.foto('enderecos_nao_ficou_pronto')
        return None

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
