# Ayla independente: produção apenas no Discord novo

Use uma aplicação Discord **nova**, com token dedicado. Nunca reutilize o
token da produção antiga ou do staging. Restrinja a instalação ao servidor
esperado e deixe a aplicação privada. Se for habilitar comandos de prefixo
e XP de mensagens, habilite Message Content Intent na aplicação dedicada.
O convite de servidor só precisa do escopo bot / applications.commands e
permissões básicas de mensagens, histórico, embeds e anexos. Não use Administrador.

1. Use um checkout independente no SHA revisado. Valide que o nome do projeto
   Compose é `ayla-discord-novo`, sem portas publicadas, sem rede
   compartilhada e sem montagem de volumes/snapshots dos ambientes existentes.
2. Guarde **só** o novo `DISCORD_TOKEN` em arquivo privado com modo 0600, fora
   do checkout e do chat. Configure o path em `AYLA_ISOLATED_CREDENTIAL_FILE`,
   os dois IDs exatos em `AYLA_NEW_DISCORD_GUILD_ID` e `AYLA_NEW_DISCORD_APP_ID`,
   e o SHA em `AYLA_ISOLATED_RELEASE_SHA`. Confira o ID do aplicativo com a
   identidade autenticada antes de publicar comandos. Provisione o volume
   novo vazio, gravável pelo UID 1000, sem tocar em outros volumes.
3. Renderize a configuração sem imprimir o token. Confirme que API, site,
   Minecraft, Natal, Last.fm, ClickUp e Lavalink continuam desligados. Suba só
   o projeto isolado. Confirme que o bot fica online e sincroniza comandos só
   no alvo. Valide saldo zerado, daily, pagamento entre duas contas de ensaio
   e XP local. Não autorize convite público se alguma validação falhar.
4. Reversão: pare somente este projeto, retire apenas a nova aplicação do
   servidor se necessário, e mantenha seu volume para reconciliação. Não faça
   `down -v` nem reinicie os bots antigo ou de staging. Não reaplique dados.

Esta estreia cobre economia e ranking local. Não liga os módulos legados e
não converte a aplicação antiga para multi-servidor. O modelo de saldo por
guild continua válido para integrar outras comunidades posteriormente.
