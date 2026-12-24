# Piloto de pontos da staff: staging

O grupo local /staff é registrado apenas quando AYLA_ENV=staging e apenas na
guild 1472950966113276068. Nenhum flag, banco ou rota da produção é alterado.
O SQLite do piloto fica no mesmo volume, em arquivo separado da carteira e
do XP de membros. O arquivo só é inicializado no primeiro comando válido.

1. O dono do Discord de staging vincula os IDs em /staff cargo e adiciona
   somente Maycon e Nick em /staff revisor. Não é preciso compartilhar token.
2. Um membro com cargo mapeado usa /staff registrar (código, faixa, evidência,
   resultado). Para o piloto, a evidência aceita é uma mensagem na mesma
   guild ou PR/issue nos repositórios da Ayla e do site.
3. Um revisor consulta /staff fila e /staff ver. /staff aprovar pede faixa,
   impacto e motivo. /staff rejeitar encerra sem pontos; /staff estornar
   cria lançamento inverso. Apenas aprovações entram em /staff rank.
4. Validar a sequência com membros de teste e registros sintéticos. Se
   necessário, estornar os registros; não editar diretamente o banco.

A primeira fase propõe pontos pela tabela, sem análise automática de
conversas e sem inferir impacto. SYS e TL ficam fora do ranking de pontos.
O painel web, coautoria, pesquisa bimestral, convites e conectores externos
não foram incluídos nessa fase; não registrar áudio nem abrir o login do
site sem resolver a restrição existente. O limite mensal usa a data de
registro em Brasília; o nível N1 a N10 usa XP acumulado aprovado.

Para remover o piloto, reverter sua mudança em develop e validar o
workflow do staging. Discord remove o grupo na sincronização da guild.
Preservar o banco separado, incluindo o histórico de revisão.

Complemento posterior do piloto: [contrato privado do Vision 7](staff-dashboard-api.md).
O servidor HTTP permanece desativado por padrão, requer infraestrutura privada
exclusiva de staging e compartilha o mesmo ledger descrito acima.
