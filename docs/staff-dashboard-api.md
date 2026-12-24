# Vision 7 — API privada de Staff, piloto de staging

## Escopo e fonte única

Esta API complementa os comandos `/staff` já existentes; não cria uma segunda
carteira ou uma segunda base de XP. O SQLite `staff_points_staging.sqlite3`,
ao lado do `LEVELS_DATABASE_PATH` da **Ayla de staging**, continua a fonte única
para registro, revisão, estorno e ranking. A guild do piloto é estritamente
`1472950966113276068` e o processo deve estar com `AYLA_ENV=staging`. Nenhuma
nova rota é adicionada à Site API pública nem aos comandos da produção.

As regras de pontuação (`POLICY=1`) são imutáveis: 15 cargos pontuáveis, 17 cargos
no catálogo (SYS e TL sem pontuação). A progressão tem dez níveis conquistáveis
(N1–N10), com 500 XP cumulativos por nível (500–5.000); N0 indica menos de 500 XP.
O saldo de XP do ledger não muda. As faixas são 5/15/30, mas apenas
as faixas previstas em cada cargo estão habilitadas. Impacto 0/5/10, positivo
somente com revisão humana, confirmação explícita da evidência e justificativa.
O registro manual apenas sugere a base, sem pontuar. Aprovar ou rejeitar uma
entrega é uma decisão única; estornar cria lançamento negativo separado.
Nem esta API nem o site verificam o conteúdo de links remotamente. O revisor
precisa ler e verificar a evidência. Aceitam-se os links já validados pelo
piloto (mensagem da própria guild, PR/issue nos dois repositórios definidos).
Não há integração automática com GitHub, IA, Discord analytics ou áudio.

O dono atual da guild pode configurar o vínculo dos códigos pontuáveis a
cargos Discord **existentes** e a lista explícita dos revisores autorizados
(Maycon e Nick no piloto). Nenhuma identificação por nome, criação de cargo,
criação de canal ou edição arbitrária da política de XP é oferecida. Um
vínculo com histórico não pode ser trocado. Configurações efetivamente
alteradas geram trilha de auditoria, inclusive pelos comandos `/staff cargo`
e `/staff revisor`; registros anteriores à nova versão não ganham auditoria
retroativa. A configuração/revogação de revisores usa IDs; habilitar exige
um membro humano atual da guild, remover também permite revogar um membro
que saiu. Ser Administrator não concede acesso de staff ou de revisão.

## Ativação futura, somente após infraestrutura aprovada

Por padrão `AYLA_STAFF_API_ENABLED=false`. Para ativar, somente no runtime
**staging**:

- `AYLA_STAFF_API_ENABLED=true`
- `AYLA_STAFF_API_PORT=8093` (porta exclusiva, ajuste se ocupada; não 8090)
- `AYLA_STAFF_API_KEY=<credencial aleatória exclusiva base64url sem padding,
  pelo menos 32 bytes; mínimo 43 e máximo 128 caracteres>`

Não coloque a chave no repositório, no log, na URL ou em JavaScript público.
Não reutilize chaves Site API, Minecraft, Discord, dashboard somente leitura
ou segredos de produção. Armazene a chave em configuração restrita de staging
e em secret binding do **Worker de staging**, nunca no browser.

O servidor aiohttp escuta apenas em `127.0.0.1:<porta>` **dentro do namespace de
rede da Ayla staging**. No Compose atual isso significa dentro do contêiner
`ayla-staging-bot`, não o loopback do host. Não alterar para `0.0.0.0`, não
publicar a porta no host, não reutilizar a rota SSH/read-only do radar. Um
conector Cloudflare Tunnel privado dedicado deve compartilhar o namespace
de rede do bot (por exemplo, serviço sidecar provisionado e auditado, com
`network_mode: service:bot` em configuração exclusiva do staging), apontar
somente para essa origem loopback e ter aplicação Access com política de
**Service Auth** exclusivamente para o Worker de staging. Validar audiência
Access na origem do túnel (e, quando aplicável ao tipo de política, revalidação
do JWT). Sem rota de fallback que exponha a API, sem acesso por navegador.
A credencial interna e a credencial Access são camadas separadas. O Worker
não deve encaminhar cabeçalhos/IDs de ator provenientes do navegador.
Nenhuma destas alterações de infraestrutura foi executada por esta branch.

Antes de qualquer teste de entrada real:

1. Validar revisão exata da branch de staging, CI, `AYLA_ENV=staging`, volume
   de dados distinto da produção e configuração antiga de `/staff`. Fazer
   backup consistente e privado do banco do piloto, não copiá-lo à produção.
2. Provisionar listener/rota privada/Access e binding de segredo apenas de
   staging. Confirmar que fora da origem/túnel não existe listener público.
3. Testar com IDs sintéticos/membros de teste na guild exata: sem chave e
   chave antiga retornam 401; guild diferente e membro sem permissão 403;
   remover cargo ou revisor impede a próxima operação; registrar, repetir,
   aprovar, rejeitar, estornar e conferir o mesmo histórico/rank via comandos
   Discord. Confirmar que nenhuma operação atinge banco/carteira de produção.
4. Confirmar callback OAuth real de staging, identidade provida somente pela
   sessão Worker, CSRF e isolamento da guild. Em caso de problemas, desligar
   `AYLA_STAFF_API_ENABLED`, remover rota/binding staging e reverter o código
   se necessário. Preservar o ledger e a trilha de auditoria; não limpar dados
   reais nem fazer restauração de banco sobre lançamentos mais recentes.

## Contrato v1

Tudo é `POST /internal/v1/staff/<operação>`, `Content-Type: application/json`,
`Authorization: Bearer <chave exclusiva>`. Sem CORS; tamanho máximo 8 KiB;
sem access log da aplicação; respostas `Cache-Control: private, no-store`.
Toda operação inclui `guild_id` e `actor_id` como **strings decimais exatas**,
derivadas respectivamente da seleção autorizada e da sessão Discord no Worker.
Não aceitar de payload de formulário, nem afirmar que uma sessão é válida
com base na presença de um ID. A API restaura identidade via Discord REST a
cada operação (gateway disponível e guild instalada), valida membro humano,
ID da guild/cargo, atribuição de revisão ou dono atual; não usa nome ou
permissão Administrator genérica. As leituras privadas verificam a lista de
revisão/vínculos na mesma transação de leitura que os dados e as mutações usam
as transações de `StaffStore`. Uma falha REST/SQLite não autoriza fallback.

Campos adicionais (nenhum campo desconhecido é aceito):

| Operação | Campos além de guild_id, actor_id | Sucesso | Acesso |
|---|---|---|---|
| `overview` | nenhum | objeto abaixo | staff mapeada, revisor, dono |
| `register` | `code`, `tier` inteiro, `evidence`, `detail` | `{id,created,suggested}` | código atribuído, não revisor |
| `queue` | `cursor` ID string ou null | `{events,next_cursor}` | revisor; pendentes em ordem crescente |
| `history` | `scope`: `self` ou `team`, `cursor`: ID string ou null | `{events,next_cursor}` | própria; `team` exclusivamente revisor |
| `event` | `event_id` string | `{event}` | próprio registro ou revisor |
| `review` | `event_id`, `decision`: `approve` ou `reject`, `tier`, `impact`, `impact_verified` boolean, `reason` | `{points}` | revisor; nunca própria entrega |
| `reverse` | `event_id`, `reason` | `{points}` magnitude positiva do XP removido | revisor; nunca própria entrega |
| `rank` | `code`, `period`: `monthly` ou `all` | `{code,month,entries,self}` | staff mapeada, revisor, dono |
| `configure-role` | `code`, `role_id` string | `{ok:true}` | dono; cargo válido da mesma guild |
| `configure-reviewer` | `member_id` string, `enabled` boolean | `{ok:true}` | dono; habilitar membro humano atual |

Registro repetido pelo mesmo membro/evidência retorna ID original e
`created:false`; duplicidade de evidência entre autores retorna 409. Revisão
ou estorno repetido retorna 409, sem segundo lançamento. Configuração do
mesmo valor é idempotente. `review` com `decision=approve`: faixa válida,
`impact` 0/5/10, `impact_verified=true` somente para bônus positivo (false
para zero), motivo obrigatório até 300 caracteres; em `reject`, `tier` e
`impact` são null, `impact_verified=false`, motivo obrigatório. Essa
confirmação é uma declaração humana, não prova automatizada de impacto.

### Respostas

`overview` inclui:

- `guild_id`, `actor_id`, `capabilities:{view,register,review,configure}`
- `roles:[{code,label,scoreable,role_id,tiers:[{tier,points,label}]}]` (17
  códigos; `role_id=null` quando não configurado, SYS/TL `scoreable:false`)
- `assigned_codes`, `levels:[{level,xp}]`, `impact_options:[0,5,10]`
- `progress:[{code,xp,level,next_level_xp}]` por código atribuído, valor
  acumulado de XP; limite final `next_level_xp=null`
- `history` contém até 25 eventos próprios mais recentes; `history_next_cursor`
  é o cursor exclusivo para a próxima página ou null
- `leadership:[{code,members,pending,approved,rejected,reversed,xp}]`, somente
  dono/revisor; `members` são autores de contribuição distintos, não a lista
  completa de funcionários. `xp` é o XP líquido. Nenhuma evidência, texto ou
  identificação individual nesse agregado. Demais papéis recebem `[]`.
- `config:{roles:[{id,name}],reviewer_ids:[string]}` apenas para dono, `null`
  demais. Somente cargos comuns na lista; nomes são rótulos, não autenticação.

`event` contém `{id,member_id,code,detail,evidence,candidate,suggested,month,
created_at,status,points,reason,reviewer_id,reviewed_at,reversal_reason}`.
IDs são strings; campos de revisão/estorno ausentes são null; `status` é
`pending|approved|rejected|reversed`. `points` no estornado preserva a decisão
original; o saldo/rank desconta o estorno. `queue` e `history` têm até 25 por
página, cursor exclusivo de ID retornado pela última página (`queue` crescente,
`history` decrescente). Apenas autor e revisor recebem evidência/texto.
`rank.entries:[{member_id,xp,level,position}]` tem até 50 resultados; empates
mantêm posição, `xp` é do período escolhido e `level` sempre acumulado.
`self:{xp,level}` também sempre é acumulado; `month=null` para `all`, ou mês
atual em Brasília para `monthly`. Nenhum ranking usa a carteira global.

Falhas JSON: `{error: código, message?: texto seguro}`. 401 `unauthorized`;
400 `invalid_request`; 413 `invalid_request` (corpo demasiadamente grande);
403 `forbidden`; 404 `not_found` (registro ausente **ou não visível**);
409 `conflict`; 503 `discord_unavailable` ou `unavailable`. Não apresentar
mensagens de erro externas desconhecidas ao navegador nem tentar fallback
que relaxe autorização. Respostas com dados são privadas ao usuário da
sessão autenticada; não cachear no CDN, telemetria, nem analytics do site.
