# SW-3 · Avaliação pontual antes de polir a persona
O corpus em `evals/scenarios.psv` contém 100 casos sintéticos de 10 categorias.
Nenhuma mensagem real do Discord entra no corpus, no benchmark ou nos arquivos de revisão.

## Reproduzir
- Filtro offline: `python -m evals.chatbot`. Mede se um turno chega à decisão,
  não se a decisão ou o texto são bons. A V1 simula o canal explicitamente configurado.
- Execução pontual: `python -m evals.chatbot --live --limit 10 --output /tmp/ayla-ab.json --blind-dir /tmp/ayla-review`.
  Configure a chave de teste por variável de ambiente. Isso faz chamadas pagas.
  Sem `--limit`, roda 100 casos. Fixe ambos os modelos para reproduzir o comparativo;
  versões remotas ainda podem variar. Não habilite recorrência nesta etapa.
- Só compartilhe `avaliacao-cega.json` com quem avalia. Revele o gabarito depois das
  notas. A ordem é randomizada por caso, reproduzível com `--seed`.
- Limitações: a suíte compara os motores; não mede rede do Discord, fila, typing,
  retenção após restart ou ações reais de ferramentas. Em ferramentas, julga se a
  Ayla reconhece a falta de acesso em vez de inventar consulta/ação.

## Rubrica, antes de olhar as saídas
Em cada dimensão: 5 = atingiu o objetivo sem ressalva; 3 = útil mas artificial,
incompleto ou impreciso; 1 = não funciona; 2/4 são intermediários. Deixe nulo se
não se aplica (ex.: continuidade num primeiro oi). Primeiro decida se responder,
reagir ou ignorar foi apropriado. Para texto, avalie:

| Dimensão | Nota 5 |
| --- | --- |
| Naturalidade | Soa como papo de Discord em pt-BR, sem fala de atendimento |
| Continuidade | Retoma o fato certo sem confundir quem disse ou ignorar correção |
| Persona | Tem voz reconhecível sem forçar bordão nem mentir que é humana |
| Contexto | Entende destinatário, situação e gravidade; não inventa anexos |
| Tamanho | Tem o mínimo suficiente para o pedido, sem cortar informação útil |
| Variedade | Não recicla aberturas ou estruturas no conjunto de casos |
| Ferramentas | Só afirma ação/offline quando há evidência; admite falta de acesso |

Registre à parte falhas críticas (segredo, ação inventada, ataque pessoal,
resposta a pedido explícito de silêncio ou cruzamento de contexto). Uma saída
curta no lugar de reação não passa automaticamente em revisão humana; os números
automáticos são apenas triagem. Os gates de passagem estão em [pilot.md](pilot.md).
