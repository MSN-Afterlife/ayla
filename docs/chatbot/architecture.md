# SW-4 · Contratos do motor conversacional

O piloto adota uma fronteira por responsabilidade. Nenhum módulo conversacional
instancia outra sessão de Discord ou escreve dados econômicos, XP ou moderação.

| Fronteira | Contrato |
| --- | --- |
| Evento / gateway | `DiscordGateway.turn` traduz mensagem Discord em `Turn`. Só usa autor pseudonimizado no contexto do modelo e não abre anexos. |
| Modelos de domínio | `Turn`, `Decision` e `Generator` em `models.py`. O engine conhece o protocolo, não o SDK da OpenAI. |
| Contexto | `input_payload` serializa dados do turno. O texto vindo do Discord fica no papel user; saídas anteriores ficam em assistant. |
| Política | `dialogue.py` decide se considera a mensagem e aplica preferências de brevidade/zoeira. Saída final tipada: reply, react ou ignore. |
| Engine | `Engine.respond(channel, turn)` controla isolamento por canal, histórico limitado, concorrência, deadline e uma reformulação no máximo. |
| Provider | `OpenAIResponses.generate` é o adapter da Responses API, com schema e sem retenção de resposta via store. |
| Resposta | `rendering.py` sanitiza o texto e limita tamanho; o evento entrega reply/reaction no Discord com menções desativadas. |

## Ativação e falha
O piloto só assume o fluxo em `AYLA_ENV=staging` com flag ligada, chave e canal
explicitamente permitidos. Fora desse recorte, V1 segue pelo evento original.
Em falha de geração, V2 não aciona outra chamada no V1; só uma mensagem
diretamente endereçada pode receber resposta curta de erro. Para rollback
operacional, desative a flag exclusivamente em staging. Veja [pilot.md](pilot.md).

## Migração incremental
O recorte atual usa RAM. Persistência e retenção (SW-7), memória (SW-8)
e enriquecimento do gateway (SW-10) seguem separadamente com isolamento e
testes. Nenhum trabalho de migração de banco ou de configuração de produção
é necessário para este esqueleto.
