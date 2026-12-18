# Ayla multi-servidor: auditoria e ordem de implantação

O novo MSN começa vazio. A mesma aplicação Discord pode estar em vários
servidores; a identidade da aplicação não é o recorte dos dados. Nenhuma
migração do Discord antigo, mudança no site ou publicação faz parte desta
primeira etapa.

## Fronteira da operação

- Discord: obtenha o ID da guild pelo evento, interação ou contexto entregue
  pela biblioteca. Uma DM sem guild não tem contexto para saldo, ranking local
  ou moderação. Nunca selecione um servidor pelo nome ou pela ordem da lista.
- Cadastre a configuração por guild: canais, cargos, recursos habilitados,
  equipe administrativa e destino de integrações. Inicialize o servidor com
  permissões mínimas e dados vazios. Confira a propriedade de canal, cargo,
  mensagem, jogo ou tarefa antes de operar sobre ele.
- APIs, filas e callbacks não herdam a confiança do Discord. Valide a
  credencial para a guild/integração autorizada (um ID no JSON não concede
  autoridade), transporte o escopo no job e revalide antes da execução. Rotas
  atuais dedicadas ao MSN ficam no contrato atual até uma migração separada.
- Tenha distinção entre controles da plataforma e da guild. Presença global,
  saúde do processo, configuração de infraestrutura e operações de outros
  serviços não viram controles de admin de comunidade.

## O que já tem escopo e o que falta

| Área | Hoje | Implementação necessária |
| --- | --- | --- |
| Saldo, daily, streak e regras | Tabelas legadas por usuário ou chave global | Primeira etapa cria tabelas novas por guild. Depois ligar saldo, daily, pagamento, comandos de admin, perfil e jogos ao mesmo serviço vinculado à guild; callbacks e reconciliação precisam do mesmo escopo. Não copiar economia legada. |
| XP e perfil | XP local e cooldown por guild; XP global e fundo de perfil por usuário | Expor ranking local como padrão; decidir se o global deve existir como opção. Se fundo/perfil for específico da guild, separar armazenamento, permissões e custos. |
| Moderação e cargos | Casos, logs e parte do RBAC por guild; modelos e imagens de embeds em armazenamento comum | Revalidar servidor de cada operação, mover personalização/arquivos para o escopo da guild e remover agregação sem alvo. Guardar ações de infraestrutura só para operadores da Ayla. |
| Chat e IA | Canal configurado e memória transiente têm escopo; persona e limites são da instância | Módulo opt-in por guild, perfil e restrições por guild, sem reaproveitar memória/jornal do servidor antigo; separar histórico, limites e tarefas. |
| Bingo, UNO, apostas e voz | Bingo registra guild, mas economia é comum; voz tem sessão por servidor | Carregar créditos e recompensas no mesmo escopo do jogo; revisar botões, interações atrasadas e recuperação de partidas. Testar voz e fila independentes. |
| Natal | Carteira/inventário por evento+membro; mural guarda guild/canal/mensagem | Criar escopo de evento por guild, escolher destinos e isolar filas de presentes, inventário e placar. Nada é importado no MSN novo. |
| Minecraft e ClickUp | Identidade Minecraft e destinos ClickUp amarrados ao serviço/instância | Não copiar vínculos; habilitar somente após configurar backend, credenciais e destinos do servidor certo. Last.fm vincula conta do usuário; revisar escopo e consentimento antes de compartilhar efeitos entre guilds. |
| Presença / presença do bot | Alterações usam presença da aplicação | Manter sob controle da plataforma; não prometer que o status padrão do mesmo bot é personalizável por servidor. |

O módulo experimental `ayla_life/economy` tem ledger separado do
`EconomyService` usado pelos comandos atuais. Se ele for ligado futuramente,
projetar escopo e chaves de idempotência por guild antes da integração. Não
criar automaticamente saldo a partir dos leitores de legado.

## Ordem e critérios de aceite

1. Auditar o escopo e manter o conserto do ID primário do MSN independente da
   política multi-servidor. Criar os dados da nova economia só com ID explícito.
2. Criar registro e configuração de guild, autorização de onboarding e política
   para comandos, DMs, componentes e tarefas em background.
3. Em dois servidores de ensaio, ligar em conjunto saldo, daily, transferência,
   perfil, jogos que usam moedas e concessões administrativas. Um único usuário
   nos dois deve ter saldos, streaks, permissões e configurações independentes;
   a guild nova não deve ler nem gravar dados antigos. Uma falha no alvo deve
   parar a operação, não desviar para outra guild.
4. Migrar os outros recursos por módulo, só então abrir o piloto do MSN novo.
   Sem mudança no site antigo. Não remover tabelas legadas nesta fase.

## Piloto Discord (staging privado, ativação manual)

A aplicação existente não é alterada por padrão. Use uma **aplicação de teste
separada**, banco e volume novos, sem bind do serviço de produção. Configure
`AYLA_ENV=staging` e `AYLA_ECONOMY_PILOT_GUILD_IDS` com os IDs de dois servidores
privados. Para teste exclusivo de Ayla não conecte a API do site, Minecraft,
integrações externas ou credenciais de produção. Não use o ID de produção na
lista, nem reutilize o ID primário configurado no staging.

O piloto registra somente carteira, daily direto no Discord, transferências,
jogos de economia já ligados à carteira e ranking local. XP de mensagens e
administração no piloto não incrementa o ranking global. Apostas com botões
são vinculadas ao servidor de origem; pagamento entre jogadores é uma única
transferência. Comandos e mensagens de servidores fora da lista são barrados,
salvo a guild primária explícita que continua no comportamento anterior.
Perfis com configurações globais, ranking global, IA/chat legado, site,
Minecraft, moderação e módulos não migrados não entram no piloto.

Ensaiar com a mesma conta nos dois servidores: resgatar daily no A e depois no
B, transferir dentro do A, verificar saldos/XP distintos, testar aposta com
botões, comparar permissões distintas e negar guild homônima não cadastrada.
Confirmar que o banco legado não mudou. Para parar o ensaio, pare a instância
isolada; não volte ao comportamento legado com a mesma instância ainda
conectada às guilds do piloto. Preserve seus dados separados.
