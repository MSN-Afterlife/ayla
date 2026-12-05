# SW-2 · Baseline do chatbot
Revisão de referência: `bb809a9cab21ff6b966bc246e6108ce96feea747` (`develop`).
Este snapshot descreve o código, não os valores de segredos nem o estado de um container.

## Caminho e contratos
1. `main.py` carrega `Settings` e cria o bot. `bot/client.py` registra
   os comandos e `setup_message_events`.
2. O evento ignora autores bot. Processa comandos e reações do UNO, filtra
   mensagens prefixadas e registra XP em guildas. O chatbot só entra depois.
3. Com canal configurado, só ele entra no chat (inclusive sem menção). Sem
   configuração, exige menção. DMs seguem esse último comportamento.
4. A chave da conversa é guilda/DM + canal. O deque guarda autor de exibição
   e texto, sem papéis, IDs de mensagem, vínculo de reply ou persistência.
5. `prompt_builder` concatena persona, comportamento, histórico e mensagem.
   `ChatEngine` envia uma única mensagem de role user ao Chat Completions.
   Depois sanitiza rótulos e o nome legado, salva o turno e envia texto no canal.
6. Rate limit e falhas da API devolvem mensagens de erro. Não há rota alternativa,
   decisão reply/react/ignore, métricas por etapa nem limite global de conversas.

## Configuração por padrão (sem segredos)
- Persona: `bot/characters/default.json`. Histórico: 12 entradas, não 12 turnos.
- Modelo de código: `gpt-4o-mini` (substituível por `OPENAI_MODEL`).
- Geração: temperatura 1,05; 220 tokens máximos; penalidades presença 0,4,
  frequência 0,55. A configuração efetiva depende do ambiente.
- `OPENAI_API_KEY` é obrigatória ao inicializar o chatbot atual. O teste
  de contrato injeta um cliente falso: não lê token nem inicia o Discord.

## Preservar e medir
Comandos, UNO, XP, economia, moderação, música e integrações não passam pelo
novo motor. Fora do piloto, o mesmo evento deve continuar funcionando como na V1.
A auditoria registra riscos: geração repetitiva, confusão de falantes,
respostas a conversas alheias, perda após reinício e mensagens de usuário
misturadas às instruções. A suíte automatizada captura esses contratos;
não mede naturalidade real sem rodar o modelo. Não use conversas reais como
fixtures. Sem merge, restart ou deploy de produção nesta etapa.
