# A mesma Ayla: carteira e ranking globais, servidores distintos

Não criar outra aplicação, não usar outro token e não mudar a carteira para
dados por guild. Saldo, sequência e cooldown diário, pagamentos e jogos
continuam usando a mesma conta Discord e os dados atuais, inclusive no novo
servidor. O XP de mensagens alimenta o ranking global e o ranking local do
servidor em que foi gerado. Não importar XP local, cargos, canais, casos ou
configurações do MSN antigo.

## Isolamento de comandos e servidor

- Liste apenas IDs novos aprovados em `AYLA_ONBOARD_GUILD_IDS`.
- Preserve a guild primária configurada e os outros servidores já atendidos em
  `AYLA_LEGACY_GUILD_IDS`. Não identifique guilds por nome. Não troque o ID do
  diretório/site nem os dados existentes. Ambas as listas devem ser revisadas
  e disjuntas. IDs não cadastrados falham fechado.
- Os servidores novos recebem a carteira global, daily direto no Discord
  (com o mesmo cooldown), pagamentos, jogos e rankings. Admins de guild
  nova não ganham comandos que alteram configurações globais, injetam XP ou
  crédito global, ou operam integrações do MSN antigo.
- Os módulos antigos não auditados para novos locais ficam desabilitados
  lá. As mensagens do servidor novo não acionam o chat legado com IA nem UNO.

## Corte sem criar outro bot

1. Guardar backup consistente e verificar a recuperação antes da mudança.
   Conferir revisão ativa, saúde, aplicação autenticada e IDs das guilds
   existentes. Configurar as listas na configuração persistente de produção
   já protegida, sem trocar token nem editar o Compose/site existente.
2. Aprovar e lançar o SHA revisado pelo fluxo manual. A mesma instância
   reiniciará brevemente; a economia não deve sofrer migração, cópia ou reset.
   Validar as três guilds legadas e esperar o bot ficar saudável.
3. Só então autorizar a instalação no novo servidor. Usar contas de teste
   para verificar saldo já compartilhado, daily único e rank global, XP
   local novo, permissões e ausência de comandos legados. Não anunciar se
   o smoke do Discord não tiver passado.
4. Reversão: retire apenas o novo servidor da abrangência do bot antes de
   recuar para código que ainda não aplica as listas por ID. Preserve
   transações da carteira global existentes. Não restaure o banco sobre
   transações novas.
