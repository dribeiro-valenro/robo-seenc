# Robô Seenc · Ações de usuários → Central de Operações

Baixa o relatório **Central de relatórios › Ações de usuários** do Seenc, todo dia de madrugada, e sobe as linhas
na Central de Operações (mesma carga da tela *Indicadores › Dados do Seenc*; subir o mesmo período de novo não duplica).

O robô faz na tela o mesmo que a pessoa faz à mão (Usuário → Ação → Período → Filtrar → Exportar planilha →
"Todos os registros" → *Minhas atividades* → espera ficar Concluído → Baixar arquivo), em ritmo humano.
Pede em lotes de até 10 e baixa os 10 cartões novos do topo. Os cartões não dizem de quem é cada exportação, e não precisa:
cada arquivo traz o operador em todas as linhas e o tipo no cabeçalho, e o portal grava por chave (baixar um arquivo a mais não duplica).
Ele conta os cartões antes e depois (paginação "1 - 25 de N"), então só baixa os que surgiram depois dos pedidos.
Para o modo mais conservador, um de cada vez, crie a Variable `ROBO_LOTE` = `1`.
Antes, pede os **totalizadores** de Central de relatórios › Expedição (Separação, Alocação e Conferência por operador, de todos os usuários) e pede o detalhado dessas 3 ações para **todos** que aparecem lá no período (inclusive quem está com N ou já saiu da empresa: tudo que tem registro entra). Se o nome não aparecer no campo Usuário do Seenc (conta apagada), o robô avisa no resumo da execução, sem contar como erro. Movimentações e Inventários (sem totalizador) seguem o `usuarios.csv`. Se o totalizador falhar, o robô segue pelo `usuarios.csv`. Para desligar: Variable `ROBO_TOTALIZADOR` = `0`.
**Não chama nenhum endpoint interno do Seenc** e não contorna captcha, 2FA
nem bloqueio do Cloudflare: se aparecer algum, ele para e avisa.

> ⚠️ Este repositório tem de ser **PRIVADO**. Nunca coloque estes arquivos no `central-operacoes` (que é público).
> Usuário e senha ficam só nos *Secrets* do GitHub, nunca no código.

## Arquivos
| Arquivo | Para quê |
|---|---|
| `config/usuarios.csv` | Quem entra no robô: `loja;usuario;acoes;ativo` (loja = DIGOS, CACAL ou DROSA). Nome **igual ao da lista do Seenc**; ações separadas por vírgula, com o nome da tela (Separações, Alocações, Inventários, Conferência para expedição), ou **`Todas`**. Movimentações fica de fora: o Seenc não exporta essa ação pela tela. `ativo` = S/N (vale só para Inventários: Separações, Alocações e Conferência vêm do totalizador e trazem todo mundo). Cadastre também quem **não** interessa (administrativo, ex-funcionário) com `N`: todo dia o robô compara com a lista de Usuário do Seenc e avisa no resumo quem está no Seenc e não está no arquivo (gente nova cujos dados não estão vindo). É o único arquivo que você mantém. |
| `robo/seletores.py` | Os textos da tela que o robô procura. Se a Weesu mudar a tela, ajusta-se aqui. |
| `robo/navegador.py` | O robô de navegador (login, pedir, coletar, diagnóstico). |
| `robo/leitor.py` | Lê o .xlsx/.csv igual à tela Dados do Seenc (mesma chave: não duplica com as cargas manuais). |
| `robo/portal.py` | Sobe para a Central de Operações. |
| `.github/workflows/seenc.yml` | Agenda (18:37) e o botão "Run workflow" (parcial, teste, diagnóstico). |

## Configuração (uma vez)
1. **Supabase › Edge Functions › Secrets**: crie `OPERACOES_ROBO_SECRET` com uma senha (o mesmo valor do PORTAL_ROBO_SECRET do GitHub). Publique a `operacoes-api` nova.
2. **GitHub › este repositório › Settings › Secrets and variables › Actions**
   - *Secrets*: o login do robô em cada Seenc (cada loja tem o seu; muda só o login): `SEENC_USUARIO_DIGOS`, `SEENC_SENHA_DIGOS`, `SEENC_USUARIO_CACAL`, `SEENC_SENHA_CACAL`, `SEENC_USUARIO_DROSA`, `SEENC_SENHA_DROSA`; `PORTAL_ROBO_SECRET` (o mesmo valor do passo 1); `PORTAL_CHAVE_PUBLICA` (a chave pública/anon do Supabase).
   - *Variables*: `PORTAL_API_URL` = `https://tmfhizqwrznlqvdndeig.supabase.co/functions/v1/operacoes-api`. Opcionais: `ROBO_LOTE` (padrão 10; 1 = um por vez) e as URLs do Seenc, que já vêm no código (`https://wms.seenc.com.br/login`, `.../app/relatorios/acoes-de-usuarios`, `.../app/minhas-atividades`); só crie `SEENC_URL_*` se a Weesu mudar o endereço.
   - A loja de cada linha é a do login (não depende da conta do marketplace). Loja sem login nos Secrets é pulada com aviso.
3. Edite `config/usuarios.csv`.

## Primeira vez: diagnóstico
**Actions › Robô Seenc › Run workflow › modo = diagnostico.** O robô só faz login em cada loja, fotografa as duas telas e
salva a lista de Usuário e de Ação do Seenc em `saida/<loja>/usuarios_no_seenc.txt` e `acoes_no_seenc.txt` (use para montar o `usuarios.csv`). No fim da execução,
baixe os artefatos `saida-<LOJA>-N` (um por loja) e mande a pasta `diagnostico` (prints + `*_controles.json`) para ajustar `robo/seletores.py`.
Depois, rode **completo** com período **ontem** e confira em *Indicadores › Dados do Seenc* a carga feita por `robo.seenc`.

## Dia a dia
- Roda sozinho de segunda a sexta às **18:37** (fechamento, todas as ações, período **Hoje**; o GitHub pode atrasar de 5 a 30 min). A operação é só de segunda a sexta: sábado e domingo o robô não roda.
- **Parcial do meio do dia:** *Run workflow* com Ações = **parcial** (só Separações de hoje). Dá para fazer pelo app do GitHub no celular.
- **Teste de tempo:** *Run workflow* com modo = **teste**: pede e baixa tudo, mostra no resumo quanto tempo cada loja levou, e não manda nada ao portal.
- Para mudar o horário, edite a linha `cron` do `.github/workflows/seenc.yml` (em UTC: horário de Brasília + 3h). Para mudar o período do agendamento, crie a Variable `PERIODO_AGENDADO`.
- Se der erro, o GitHub manda e-mail; o resumo fica na própria execução e os prints de cada falha ficam nos artefatos `saida-<LOJA>-N` (3 dias). As 3 lojas rodam ao mesmo tempo, cada uma num job.
- Para recarregar um período: *Run workflow* com um dos períodos prontos do Seenc (últimos 7/15 dias, semana ou mês anterior…). Para rodar uma loja só, troque o campo *Lojas*.
- **Período específico (meses anteriores, histórico):** *Run workflow* com Período = **personalizado** e preencha **De** e **Até** (dd/mm/aaaa; Até vazio = hoje). O robô divide em meses do calendário e, para cada mês, faz o mesmo que você faz à mão: abre o calendário do campo Período, volta com a seta até o mês, clica no dia inicial e no final e confirma. Máximo de 6 meses por execução; cada mês leva ~15-30 min por loja (as 3 lojas rodam juntas). Comece com um mês e uma loja para medir os minutos.
- Se uma loja falhar (ex.: senha trocada), as outras continuam.
- Ação em que o Seenc respondeu "sem registros" para todo mundo fica registrada no portal como **sem movimento** (em vez de "falta"), para você saber que o robô passou por aquele período.
- O GitHub pausa agendamentos de repositório sem nenhuma alteração por 60 dias: se isso acontecer, é só reativar em Actions.

## Estoque e vendas (workflow "Robô Seenc · Estoque e vendas", desde 09/12/2026)
- Substitui a API Weesu para o estoque: Central de relatórios › Estoque › "Estoque alocado por variação e posição" → Gerar relatório
  → Minhas atividades → Baixar arquivo → substitui o estoque da loja no portal (Gestão - Estoque e Ressuprimento - Cross).
- Roda sozinho de segunda a sexta por volta das 05:41 e 11:43 (o GitHub pode atrasar até 30 min). Para rodar na hora: Actions › Robô Seenc · Estoque › Run workflow.
- `estoque_teste` baixa e confere o arquivo sem enviar nada ao portal.
- Travas: arquivo com menos de 50 linhas com saldo não substitui nada; se os SKUs não baterem com a loja, o portal recusa.
- Depois do login, o aviso "Novidades do Seenc WMS" (versão nova) é fechado marcando "Não exibir novamente" (vale para os dois robôs).
- Se falhar, o estoque anterior continua valendo e dá para subir o arquivo à mão em Gestão - Estoque › "⇪ Estoque do Seenc".
- Vendas (rodada das 05:41 ou Run workflow com "vendas" marcado): Central de relatórios › Vendas › "Vendas por variação" (mês e ano, só cross)
  do mês corrente, contando até ontem; nos 3 primeiros dias do mês também o mês anterior fechado. Substitui as vendas do mês no portal
  (mesmo efeito do "⇪ Vendas do Seenc" do Ressuprimento). Com a API de pedidos parada, a curva do Ressuprimento usa só esse relatório.

## Rodada do ressuprimento (12:41, seg a sex) — desde 09/12/2026
- Workflow "Ações de usuários" disparado pelo Supabase às 12:40 (ou Run workflow com Ações = parcial, ou o botão "Atualizar estoque e separações agora" no Ressuprimento): estoque por posição + só Separações de hoje.
- A curva do Ressuprimento - Cross passou a usar as separações Cross (não mais as vendas), com o parcial de hoje. O operador imprime a lista às 13h.
- Totalizador vazio ou sem o dia de hoje não tira mais ninguém da coleta: vale o usuarios.csv (bug de 09/12: as rodadas de "hoje" vinham com 0 arquivo).

## Quem dispara o robô (desde 09/12/2026)
- O agendamento do GitHub atrasava horas (o fechamento das 18:37 chegou a rodar às 03:04 do dia seguinte e o "hoje" virava o dia errado → 0 arquivo).
- Agora o pg_cron do Supabase chama a operacoes-api (`/robo/disparar`), que dispara o workflow pela API do GitHub: 05:41 estoque · 12:40 ressuprimento · 18:37 fechamento, seg a sex.
- Precisa do segredo GITHUB_ROBO_TOKEN no Supabase: token fine-grained só deste repositório, permissão Actions: Read and write. Histórico em `operacoes.robo_disparos`.
