# Miniplayer contextual — piloto de staging

O painel Syntheria não reproduz nem busca música: ele mostra os metadados
mínimos do player já ativo da Ayla no Discord e permite pausar, continuar,
pular a faixa e ajustar o volume. Não há busca, fila, reprodução nova,
URLs, capas remotas ou áudio enviado ao navegador.

## Ativação (não automática)

O bot monta **somente** os dois caminhos POST
`/internal/v1/miniplayer/status` e `/internal/v1/miniplayer/control`
no AppRunner privado **já existente da Staff (loopback)**. A API staff,
ambiente staging e ID exato do piloto devem estar configurados. O bearer
de cada serviço é independente: os caminhos da Staff recusam o bearer do
Miniplayer e vice-versa. O túnel já protegido por Cloudflare Access pode
transportar os dois caminhos com o mesmo service token de host; isso **não**
é autorização interna, e o bearer de miniplayer jamais autoriza staff.

Configuração bot (desativada por padrão):
- `AYLA_ENV=staging`, `AYLA_STAFF_API_ENABLED=true` e configurações staff
  privadas já existentes, sem mudar a porta ou o listener.
- `AYLA_MINIPLAYER_API_ENABLED=true`
- `AYLA_MINIPLAYER_GUILD_ID=1472950966113276068`
- `AYLA_MINIPLAYER_API_KEY`: segredo dedicado aleatório de 43–128 caracteres
  URL-safe, obrigatoriamente distinto de tokens/chaves existentes.

Worker staging (`https://staging.aylaweb.site`) usa sua origem staff e
credenciais externas existentes (`https://staff-api-staging.aylaweb.site`),
e **outra chave interna** `AYLA_MINIPLAYER_API_KEY`. Variáveis explícitas:
`MINIPLAYER_ENABLED=1`, `MINIPLAYER_ENVIRONMENT=staging`,
`MINIPLAYER_GUILD_ID=1472950966113276068`. Nada disso é necessário para
a aplicação normal ou produção. Remova/desative a flag para voltar ao
comportamento anterior. Não registre segredo em logs, código ou HTML.

## Contrato e escopo

POST status: `{"guild_id":"<piloto>","actor_id":"<identidade OAuth>"}`.
Resposta inativa: `{"guild_id":"...","actor_id":"...","active":false}`.
Ativa: os mesmos campos mais `revision` (hash opaco da geração do player),
`state` (playing/paused), `title`, `artist`, `duration` (segundos ou
null), `position` (segundos), `volume` (0–200).

POST control: os dois IDs mais `action` (pause/resume/skip/volume),
`revision` da última leitura e `volume` (inteiro 0–200 somente para volume;
null para demais). O controle usa a mesma resposta. Apenas o Worker
deriva os IDs da sessão. O navegador não recebe actor/guild IDs da API
e envia CSRF derivado da sessão a cada ação. A UI não repete ações em falha.

O bot exige gateway pronto, guild exato disponível, player e voice client
já existentes e conectados, próprio membro Ayla no mesmo canal, membro
humano atual no mesmo canal com view_channel + connect e faixa ativa.
Leituras usam estado atual do gateway (sem REST a cada poll). Cada controle
faz fetch_member do Discord, revalida membro e canal dentro das travas de
voz/avanço, e compara a revisão opaca. Pular marca a revisão anterior como
pendente antes de enviar a operação: não repete em resultado ambíguo.
Pausar/continuar seguem operações nativas e volume Lavalink aguarda a
resposta do backend antes de declarar sucesso. Não são adicionadas novas
permissões administrativas nem muda a lógica de comandos Discord antigos.

## QA manual controlado após eventual deploy

1. Entrar em conta piloto sem call: painel não mostra o player.
2. Entrar no canal onde a Ayla já está tocando áudio de teste autorizado:
   no próximo poll deve aparecer título/estado. Expandir/recolher e
   confirmar que o progresso e volume correspondem ao player.
3. Com participantes cientes, pausar/continuar/pular/ajustar volume e
   conferir no Discord. Sair/mudar de canal: some na próxima leitura.
4. Confirmar conta de outro canal/servidor sem dados e chamadas antigas
   recusadas. Validar Staff normal, login e isolamento de produção.

Os testes automatizados usam exclusivamente tracks/metadados sintéticos e
clients simulados. Eles não conectam ao Discord nem disparam áudio.
