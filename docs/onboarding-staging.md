# Assistente de configuração da Ayla — piloto de staging

## Escopo
O MVP prepara os 15 cargos pontuáveis da staff (SUP, MOD, OP, COD, CHT, VCE,
EVT, DEV, PJT, ART, SND, MDG, UIX, MKT, PTN), uma categoria privada
`Ayla · Administração`, os canais de texto `ayla-config` e `ayla-logs`,
e o canal de voz `ayla-staff`. Cargos novos têm zero permissões próprias,
não são destacados nem mencionáveis. A categoria e os canais negam
`View Channel` a `@everyone` e autorizam apenas a própria Ayla explicitamente;
administradores mantêm o acesso inerente à sua função. Nada é atribuído a
membros. Não habilita integração de DEV, revisão, SYS/TL, moderação, economia,
ou entrega/configuração automática de logs.

O administrador atual do servidor pode criar os recursos mostrados no plano.
Apenas o dono atual pode vincular cargos criados e identificados pelo
assistente aos códigos de staff. Vínculos existentes nunca são substituídos.
Não são criados administradores, alteradas posições de cargos, editados,
movidos, removidos ou adotados recursos por nome.

## Habilitação operacional (nenhuma mudança real na preparação deste MVP)

- Bot: `AYLA_ENV=staging`, staff API já ativa
  (`AYLA_STAFF_API_ENABLED=true`, `AYLA_STAFF_API_PORT` e chave staff existentes).
- Bot: `AYLA_ONBOARDING_API_ENABLED=true` e
  `AYLA_ONBOARDING_API_KEY=<segredo aleatório exclusivo, 43–128 caracteres base64url>`.
- Worker staging: `ONBOARDING_ENABLED=true` e mesma
  `AYLA_ONBOARDING_API_KEY` como secret de Worker, nunca como plain_text ou no cliente.
- O Worker usa o host `AYLA_STAFF_API_ORIGIN` e os dois vínculos
  `AYLA_STAFF_CF_CLIENT_ID`/`AYLA_STAFF_CF_CLIENT_SECRET` **somente para o transporte Access**
  do listener privado existente. O bearer de onboarding é distinto do bearer
  staff. Não há novo listener nem novo túnel. Confirme que o Access existente
  cobre os caminhos /internal/v1/onboarding/preview e /internal/v1/onboarding/apply.
- Permissões mínimas da própria Ayla: Manage Roles (top role acima do @everyone),
  Manage Channels, View Channel, Read Message History, Send Messages, Connect.
  Não é necessário conceder Administrator à Ayla; outras restrições do Discord
  serão respeitadas e uma falha bloqueará a execução.
- O piloto é exclusivo do guild ID `1472950966113276068`. Os flags são desligados
  por padrão, e produção retorna 404 nas rotas não montadas.
- Executar um único processo do bot para o piloto (como o deploy de staging atual).

## Contrato HTTP privado

Todos os métodos são POST JSON, sem cache, sem CORS público, no mesmo listener
loopback da staff. Authorization: Bearer com a chave exclusiva, e Cloudflare
Access no túnel. Guild/actor IDs em strings; o Worker deriva o ator da sessão.

- `/internal/v1/onboarding/preview`: `{guild_id,actor_id}`.
  O backend consulta membro, permissões (Administrator), cargos e canais
  atuais. Retorna os recursos como create/bind/preserved/blocked, motivos,
  IDs exatos quando disponíveis, estado da última execução e token de plano
  assinado com HMAC. Nada é criado. O token inclui guild, ator, revisão do
  template, digest do plano, TTL 180 segundos e nonce de uso único.
- `/internal/v1/onboarding/apply`: `{guild_id,actor_id,token}`.
  Revalida o membro e o plano integral antes de enfileirar; plano inválido,
  expirado, alterado, consumido ou execução concorrente retorna 409. O 202
  confirma somente que foi iniciada. O cliente consulta novamente preview
  para acompanhar. Cada operação revalida a autorização e o estado exato
  de seu item antes de criar; vínculo automático revalida o dono novamente.
  A execução serializada é interrompida se houver falha ou alteração.
- 400 payload inválido, 401 credencial inválida, 403 autorização indisponível,
  409 conflito, 503 indisponibilidade. O backend não retorna corpos de erro
  do Discord nem a chave ou outras credenciais.

## Persistência e recuperação
O arquivo `onboarding.sqlite3` é vizinho de `staff_points.sqlite3` no volume
privado de dados. A tabela de jobs guarda identificador, ator, status e hash de
token consumido; a tabela provisioned guarda guild/item/ID Discord exato. A
reserva `pending` é gravada antes da chamada Discord. Se Discord ou a gravação
local falharem depois de uma mutação, a tentativa fica bloqueada e não é
automaticamente repetida, nem adotada pelo nome. Após reinício, jobs em
andamento ficam interrompidos e ações já completadas permanecem preservadas.
Recursos existentes sem vínculo registrado de mesmo nome ficam bloqueados.
Não há rollback destrutivo. Se uma ação ficar incerta, o operador deve
verificar o audit log do Discord e o ID exato na área privada; uma reconciliação
manual auditada separada é necessária, não simplesmente editar a tabela ou
repetir o job. Se o dono mudar, o assistente não sobrescreve vínculos atuais.
Um job "complete" representa apenas as ações aprovadas, não os itens bloqueados.

## QA
Os testes exercitam o listener aiohttp e o ledger SQLite real com Discord
sintético: autenticação, Administrator e dono atual, isolamento de guild,
plano expirado/adulterado/ausente, reenvio concorrente, colisão sem adoção,
permissões reduzidas, autoria de vínculos, idempotência e falha incerta com
registro persistente. Não autenticam em Discord real e não criam recursos
reais. O teste de aceitação em staging real requer que o dono revise a prévia
antes de aprovar qualquer criação.
