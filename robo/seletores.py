"""Textos da tela do Seenc (wms.seenc.com.br, Material UI) que o robô procura. Quando a Weesu mudar a tela, é aqui que se ajusta.

Tudo é por TEXTO visível ou rótulo acessível (o que a tela mostra), não por posição nem por classe CSS (as classes
css-xxxx do Material UI mudam a cada versão). Expressões são regex sem diferença de maiúsculas.
Mapeado a partir da gravação de passos de 26/11/2026 (Central de relatórios › Ações de usuários e Minhas atividades).
Se um passo falhar, o robô salva print + HTML da tela em saida/<loja>/erros/ para ajustar estes textos.
"""

# Login
LOGIN_USUARIO = r'usu[aá]rio|e-?mail|login'          # rótulo ou placeholder do campo de usuário
LOGIN_BOTAO = r'^\W*(entrar|acessar|login|logar)\W*$'

# Central de relatórios › Ações de usuários
ROTULO_USUARIO = 'Usuário'        # Autocomplete: digita o nome e escolhe na lista
ROTULO_ACAO = 'Ação'              # Select: abre a lista e escolhe (Separações, Movimentações, Alocações, Inventários, Conferência para expedição)
ROTULO_PERIODO = 'Período'        # campo só leitura: abre o painel com os períodos prontos + calendário
BOTAO_CONFIRMAR_PERIODO = r'^\W*Confirmar\W*$'
# 28/12: o Seenc trocou o "Filtrar" por "Atualizar" (os filtros passaram a valer sozinhos; o botão recarrega a lista)
BOTAO_FILTRAR = r'^\W*(Filtrar|Atualizar)\W*$'
TEXTO_VAZIO = r'nenhum[a]? .{0,40}encontrad|n[aã]o h[aá] registros|\b0\s*-\s*0 de 0\b'
BOTAO_EXPORTAR = r'^\W*Exportar planilha\W*$'
OPCAO_TODOS = r'Todos os registros'
BOTAO_EXPORTAR_TODOS = r'^\W*Exportar todos os registros\W*$'
TEXTO_SUCESSO = r'Exporta[cç][aã]o solicitada com sucesso'
BOTAO_FECHAR = r'^\W*Fechar\W*$'

# Períodos prontos do painel do campo Período
PERIODOS = {
    'hoje': 'Hoje',
    'ontem': 'Ontem',
    'ultimos_7': 'Últimos 7 dias',
    'ultimos_15': 'Últimos 15 dias',
    'semana_atual': 'Semana atual',
    'semana_anterior': 'Semana anterior',
    'mes_atual': 'Mês atual',
    'mes_anterior': 'Mês anterior',
}
# Período personalizado: o calendário do mesmo painel mostra 2 meses ("Setembro 2026" e "Outubro 2026") com setas ‹ ›
MESES_CALENDARIO = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro']

# Minhas atividades (cartões: "Exportação de pedidos de separação" · Concluído · Expira em … · botão Baixar arquivo)
BOTAO_ATUALIZAR = r'^\W*Atualizar\W*$'
BOTAO_BAIXAR = 'Baixar arquivo'
TEXTO_CONCLUIDO = r'Conclu[ií]do'
TEXTO_ERRO = r'\bErro\b|\bFalhou\b|\bFalha\b|Cancelad'
TEXTO_TOTAL = r'\d+\s*-\s*\d+\s+de\s+(\d+)'       # paginação "1 - 25 de 705"

# Central de relatórios › Expedição (totalizadores por operador: uma linha por operador e dia, de todos os usuários)
BOTAO_GERAR = r'^\W*Gerar relat[oó]rio\W*$'
TEXTO_SUCESSO_TOT = r'Relat[oó]rio solicitado com sucesso'

# Aviso "Novidades do Seenc WMS" que aparece depois do login quando sai versão nova (gravação de 09/12/2026):
# marcar "Não exibir novamente" e clicar em "Fechar". Se não aparecer, o robô segue normalmente.
TEXTO_NAO_EXIBIR = r'N[aã]o exibir novamente'
TEXTO_NOVIDADES = r'Novidades do Seenc'

# Central de relatórios › Estoque › cartão "Estoque alocado por variação e posição" (Posição atual, sem período) → Gerar relatório
# → "Relatório solicitado com sucesso" → Minhas atividades → cartão "Estoque alocado por variação e posição - dd/mm/aaaa hh:mm" → Baixar arquivo
CARTAO_ESTOQUE = 'Estoque alocado por variação e posição'
CARTAO_ESTOQUE_RX = r'Estoque alocado por varia[cç][aã]o e posi[cç][aã]o'

# Central de relatórios › Vendas › cartão "Vendas por variação" (Mês e ano; só pedidos cross; kits pelos componentes)
# → Minhas atividades: "Vendas por variação - MM/AAAA" (o cartão só traz a data do pedido, sem hora)
CARTAO_VENDAS = 'Vendas por variação'

# Cadastros › Endereços › Endereços de estoque (gravação de 22/12/2026): a tela abre com o diálogo "Selecionar Armazém"
# (campo Armazém → opção → "Selecionar"); depois "Exportar planilha" → "Todos os registros" → "Exportar todos os registros"
# → Minhas atividades: cartão "Exportação de endereços de estoque" (só a data, sem hora) → Baixar arquivo
URL_ENDERECOS = 'https://wms.seenc.com.br/app/cadastro/armazens/0/enderecos'
ROTULO_ARMAZEM = 'Armazém'
BOTAO_SELECIONAR = r'^\W*Selecionar\W*$'
CARTAO_ENDERECOS_RX = r'Exporta[cç][aã]o de endere[cç]os de estoque'
# armazém de cada loja: desde 27/12 (Douglas) as 3 lojas usam o "Padrão" (o "Galpão" da Digos foi renomeado). Mudou de novo? Ajustar aqui.
ARMAZEM_LOJA = {'DIGOS': 'Padrão', 'CACAL': 'Padrão', 'DROSA': 'Padrão'}
