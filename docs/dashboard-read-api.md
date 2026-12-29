# Syntheria 7: contrato privado de leitura (piloto de staging)

O servidor do dashboard é separado da API pública do site. Não é montado em produção nem por padrão. Para habilitar em staging: AYLA_ENV=staging, AYLA_DASHBOARD_READ_API_ENABLED=true, DASHBOARD_READ_API_KEY (exclusiva) e DASHBOARD_READ_API_PORT (porta dedicada, sugerida 8092 se livre, diferente das portas Site API e Staff). Escuta somente em 127.0.0.1 dentro do namespace de rede do processo da Ayla. O túnel/sidecar privado deve compartilhar esse namespace ou usar outra ligação privada deliberadamente aprovada; não publique portas no host nem reaproveite a rota/chave administrativa do site. Nenhuma alteração operacional faz parte desta branch.

Envie Authorization: Bearer <credencial exclusiva de leitura> de um backend confiável, sobre uma rota privada Cloudflare Access. Token independente de no mínimo 32 bytes aleatórios em base64url sem padding, não enviar ao navegador nem salvar em Git. Sem CORS; access logs desligados na aplicação. A identidade actor_id precisa sair de uma sessão autenticada do dashboard, nunca de um dado informado pelo navegador. O endpoint só lê Discord e não aprova cargo, comando ou qualquer alteração.

## POST /internal/v1/dashboard/installed

Corpo JSON: {"guild_ids":["100000000000000001"]}. Até 200 IDs de guild como strings decimais exatas, sem duplicatas. Resposta: {"installed_guild_ids":["100000000000000001"]}, identificando apenas os IDs solicitados que constam no gateway da Ayla e estão disponíveis. ID ausente não é evidência de ausência do bot quando o gateway está indisponível. A lista não representa permissões do usuário.

## POST /internal/v1/dashboard/authorize

Corpo JSON: {"guild_id":"100000000000000001","actor_id":"123456789012345678"}. Resposta: {"authorized":true} apenas para guild disponível na Ayla e ao verificar o ator **agora** no mesmo servidor: membro humano proprietário ou bit Administrator via dados novos do Discord. A resposta negativa não distingue bot ausente de não administrador. O endpoint não fornece nomes, listas de membros ou cargos. Nunca reusar esse retorno em uma operação posterior sem revalidação no ponto da operação.

## Falhas

401 para credencial inválida, 400 para tipo/estrutura/IDs, 413 para tamanho, 503 quando é impossível confirmar o estado do Discord. Falhas são bloqueios, nunca uma autorização. Recorte atual não implementa ainda divulgação de dados do servidor, moderação, avisos ou staff.

O Worker staging deve usar origem e credencial Access próprias, além do bearer acima nos bindings AYLA_READ_API_ORIGIN, AYLA_READ_API_KEY, AYLA_READ_CF_CLIENT_ID e AYLA_READ_CF_CLIENT_SECRET. Não reutilizar credenciais Staff, Onboarding, Miniplayer, Site API, Minecraft ou do radar. Verificar listener loopback no namespace do bot, política Service Auth e ausência de porta pública; confirmar os endpoints com IDs de teste e membro atual no Discord somente com autorização. O front nunca recebe os segredos. Desligar o flag e remover bindings de leitura de staging permite desativar esta conexão sem modificar dados. Promoção para produção requer PR e rollout separados.
