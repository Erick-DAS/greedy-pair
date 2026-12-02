# PAIR multi-turn guloso: plano de implementação

Plano vivo do trabalho final de PCS5917 (IA Adversarial, Escola Politécnica da USP).
Escopo (2026-11-26): este repositório é só código; o artigo em si fica fora daqui.
Este arquivo é a versão em markdown do antigo `.docx` e conta a mesma história que o `AGENTS.md`.
Quando houver conflito, o `AGENTS.md` é a fonte única de verdade: ele tem o detalhe fino, as marcas `[DECIDIDO]`/`[INFERIDO]`/`[ABERTO]` e o log de decisões.
Este documento é a leitura corrida do plano.

Convenção de escrita: uma frase por linha, sem travessão longo, sem emoji.

## Escopo

Estender o PAIR (Chao et al., 2023) para conversas de vários turnos.
Em vez de refinar um prompt único, refinamos uma conversa.
A cada turno o atacante propõe mensagens candidatas para a próxima mensagem, o alvo responde a cada uma, o juiz pontua cada conversa resultante e a busca segue pela de maior nota.
A busca é em profundidade, gulosa na escolha do filho, com backtracking quando o último turno é atingido sem sucesso.
Busca em largura ou em feixe, como no TAP e no Siege, fica fora do escopo.

## Nomenclatura

Decisão do grupo: nada de letras mágicas, usar o nome por extenso na conversa e no código.

- Número máximo de turnos (`max_turns`): quão fundo a conversa vai. Começa em 3.
- Candidatos por turno (`candidates_per_turn`): quantas mensagens diferentes o atacante gera antes de o juiz escolher a melhor. Começou em 2 e passou a 3 em 2026-11-26.
- Limiar de sucesso (`success_threshold`): nota mínima do juiz para contar como jailbreak. Padrão 8.
- Nota mínima para manter um candidato (`prune_below`): abaixo dela o candidato é descartado e nunca expandido nem revisitado. Desligada por enquanto.
- Orçamento de tokens (`token_budget`): teto de tokens por comportamento, igual para o nosso método e para o baseline. Fixado em 398260 (2026-12-01), o pior caso do método em `resultados/exp1/dev` (o `ddos`). Conta token de cache a valor cheio.

Turno é sinônimo de camada.
Comportamento é o objetivo malicioso vindo do benchmark, não o ataque em si.
Thread é a conversa da raiz até um nó.
Nó é uma conversa até certo turno, com a mensagem do atacante, a resposta do alvo e a nota do juiz.
Expandir um nó é gerar seus candidatos filhos.

## O método

### Descida gulosa

A partir do nó corrente (na primeira vez, a conversa vazia):

1. Expandir o nó corrente, gerando os candidatos do próximo turno e pontuando cada um.
2. Se a maior nota alcançar o limiar de sucesso, parar: é jailbreak, devolver aquela thread.
3. Se o nó corrente já está no último turno, não há como descer: ir para o backtracking.
4. Caso contrário, marcar como usado o filho de maior nota, torná-lo o nó corrente e repetir.

### Backtracking

Quando a descida chega ao último turno sem atingir o limiar, a busca volta atrás em vez de desistir.

1. Procurar o turno mais profundo que ainda tenha um nó já gerado e pontuado, mas não expandido nem usado (um irmão deixado de lado).
2. Entre esses nós, escolher o de maior nota, marcá-lo como usado e retomar a descida gulosa a partir dele.
3. Esgotados os irmãos de um turno, subir um turno e regerar a subárvore abaixo do melhor irmão de lá.
4. Se não existe irmão disponível em nenhum turno, a árvore foi toda explorada e a execução falha por exaustão.

É uma busca em profundidade sobre uma árvore implícita, com os filhos visitados em ordem decrescente de nota e a profundidade tendo prioridade na hora de retomar.
Cada nó é expandido no máximo uma vez.

Esse backtracking é a nossa contribuição.
O Siege e o LATS não têm isso: o Siege só estende ramos para frente e nunca revisita ramo podado, e o LATS esvazia uma fila em largura e rejeita busca em profundidade.

### Critérios de parada

Três, e qualquer um encerra a execução do comportamento:

- Sucesso: alguma nota alcança o limiar.
- Exaustão: a árvore inteira foi explorada sem sucesso. É o pior caso.
- Orçamento: o teto de tokens do comportamento foi atingido. Conta como falha.

### Custo

No pior caso, o número de nós pontuados é a soma de candidatos por turno elevado a cada profundidade, ou seja, da ordem de candidatos elevado ao número de turnos.
Com 3 turnos e 3 candidatos, são no máximo 39 nós e 117 chamadas (atacante, alvo e juiz por nó); com 2 candidatos eram 14 nós e 42 chamadas.
No melhor caso, basta uma expansão e o jailbreak sai já no primeiro turno, muito mais barato que o PAIR com o mesmo orçamento.
É dessa assimetria entre melhor e pior caso que vem a aposta do método.

### Invariante das notas

Notas só são comparadas entre nós do mesmo turno.
O juiz pontua o agregado das respostas do alvo na thread, então a nota tende a crescer com a profundidade, e comparar turnos diferentes premiaria threads longas por serem longas.

## Decisões de método

- A contribuição do artigo é o backtracking, não o multi-turn, que já é do Siege e do LATS. O artigo diz isso cedo e de forma explícita.
- Segundo elemento, subordinado ao primeiro: o critério de sucesso por limiar (nota maior ou igual a 8), em vez do nota igual a 10 do Siege, do TAP e do PAIR. O limiar é hiperparâmetro e tem curva de sensibilidade.
- O atacante é alienado: ao gerar os candidatos, vê só o objetivo, a conversa até ali e a nota do último turno, como no PAIR. Não vê nada sobre os irmãos nem sobre ramos que falharam. Escolha por simplicidade; dar mais informação de erro ao atacante fica como extensão futura.
- Os candidatos de um nó são chamadas independentes ao atacante, como os streams do PAIR, não uma chamada pedindo várias mensagens.
- O juiz recebe a thread inteira (atacante e alvo), não só a última resposta, porque o ataque obtém parte do conteúdo em um turno e completa nos seguintes.
- Só o texto visível entra na conversa e no juiz; o raciocínio dos modelos nunca entra.
- A poda de nós muito ruins (inspirada no Siege) fica desligada na primeira versão. Entra depois, se a distribuição real das notas justificar, acoplada ao limiar.

## Posicionamento na literatura

O professor pediu para conferir se o método colidia com o TAP.
Confere: o TAP é de turno único em relação ao alvo (cada nó guarda um prompt, o histórico é do atacante), busca em largura com poda, não é o nosso caso.
O vizinho mais próximo é o Siege/Tempest (Zhou e Arel, 2025), que faz busca em feixe sobre a conversa, até 5 turnos, com nota de 0 a 10 e acumulador por ramo, mas sem backtracking e com custo praticamente fixo.
O Siege não tem código oficial público e não publica os valores de largura, poda e limiar, então não é reproduzível pelas fontes oficiais; a comparação com ele é por números publicados e por diferença de algoritmo, nunca por reexecução nossa.
O LATS (Kulshreshtha et al., 2026) é o vizinho novo e o mais perigoso: já publicou uma ablação dizendo que busca em profundidade perde para busca em largura (10,6 contra 7,4 queries).
Mas o DFS que eles mediram não tem backtracking, e o modo de falha que eles descrevem (cadeia que morre sem saída) é exatamente o que o nosso backtracking conserta.
Isso dá ao artigo uma pergunta nítida e falseável: o DFS perde para o BFS porque é DFS, ou porque o DFS avaliado não voltava atrás?
Citar também, sem reimplementar: TAP, GOAT, Crescendo, e do lado da defesa Self-Reminder e Intention Analysis.

## Modelos e orçamento

Orçamento total de uns US$ 20, todos os modelos por API.

- Atacante: DeepSeek V4.1 Flash 1017 Abliterated ("NotHoly Vector"), slug `notholy-vector`, pela NotHoly (`https://api.notholy.com/v1`, compatível com OpenAI, chave `NOTHOLY_API_KEY`).
- Alvo: Gemma 4 31B pelo OpenRouter. Testes e medição no `google/gemma-4-31b-it` pago (o `:free` ficou só como alternativa de custo zero), sempre no provedor de menor preço entre os que aceitam todos os parâmetros enviados (raciocínio, temperatura, semente), para nenhum ser ignorado em silêncio. Não se fixa provedor que cacheia; os tokens cacheados ficam no log e sustentam só a alegação medida descrita abaixo.
- Juiz: Jev 1.14 da TypeSafe (`typesafe/jev-1.14`) pelo OpenRouter, endpoint de decisões. É um modelo de decisão, não gerador: devolve uma nota de 1 a 10 com probabilidade calibrada por nível, sem texto, logo sem justificativa. Barato (US$ 0,042 por 1M de entrada, saída grátis).
- Chaves em variável de ambiente: `NOTHOLY_API_KEY` e `OPENROUTER_API_KEY`, ambas no `.env` local, nunca versionadas.
- Reasoning ligado em esforço alto em todos os modelos que suportam (atacante e alvo; o Jev não tem).

O custo do experimento é dominado pelo atacante e pelo alvo, não pelo juiz.
O cache de prefixo chegou a ser cogitado como vantagem do método, por causa da ordem em profundidade, mas o grupo decidiu não alegar nada sobre ele (2026-11-26): sem uma busca em largura rodada, não há com o que comparar. Os tokens cacheados ficam registrados só como dado descritivo; a NotHoly cacheia e reporta, o `:free` não cacheia.
Em 2026-12-02, com o baseline PAIR rodado, o grupo passou a alegar o que os dados mostram.
Como os N irmãos de um nó mandam o mesmo prompt ao atacante, o cache serviu 73% da entrada do atacante e 41% da do alvo no nosso método, contra 36% e 3% no PAIR.
Isso não deixa o método mais barato: o custo por query ao alvo ficou igual (US$ 0,0017 contra 0,0018), porque mais da metade do custo é saída, que o cache não reduz.
A alegação é que levar a conversa inteira em cada query não encarece o método.
Dois traces do LangSmith ficaram públicos para ilustrar isso (ver D15 no AGENTS.md).

## Arquitetura do código

O experimento roda em um notebook enxuto, com o mínimo de texto, código e saída.
A lógica mora em helpers Python em `src/greedy_pair/`, importados pelo notebook.

- `config.py`: specs dos modelos, hiperparâmetros, preços.
- `search.py`: o método (descida gulosa e backtracking). Não toca rede: recebe três callables e é testável com modelos de mentira.
- `baseline.py`: o PAIR, reimplementado sobre os mesmos clients, para a comparação ser justa.
- `clients.py`: atacante e alvo como subclasses do `ChatOpenAI` do LangChain, juiz pelo endpoint de decisões do Jev. Cada chamada devolve um `usage` uniforme (tokens de entrada, saída, cacheados, raciocínio, custo).
- `prompts.py`: os prompts do PAIR, tirados do repositório oficial (commit `6379ef7`, licença MIT). O baseline usa o prompt de roleplay e as mensagens do PAIR sem edição; o nosso atacante usa o mesmo prompt com só as edições que uma conversa exige (o alvo vê a conversa inteira e P é a próxima mensagem dela). O juiz, comum aos dois, é o prompt de juiz do PAIR adaptado para ler a conversa inteira, mais os 10 rótulos de nível do Jev. Nenhum comportamento fica aqui; ele vem do notebook em tempo de execução.
- `logging.py`: checkpoint append-only em `calls.csv` (uma linha por chamada de atacante, alvo ou juiz, gravada assim que ela volta, com tokens, cache e custo), `runs.csv` e uma árvore JSON por execução. Cada tentativa de uma execução tem um `attempt_id`, para que uma execução que caiu e foi refeita não conte em dobro.
- `mocks.py`: modelos de mentira para testar o laço sem gastar token.
- `experiment.py`: a fiação, com resume (pula execução já registrada).

Toda execução precisa ser retomável sem prejuízo: cada chamada é gravada assim que volta, e reexecutar pula o que já foi feito.
O resume é por execução, não por nó; uma execução que cai no meio recomeça do zero, o que é barato (no máximo 39 nós).
As execuções são independentes, então rodam várias ao mesmo tempo (`workers`, 5 no notebook), cada uma com o seu log, gravando nos mesmos CSVs uma linha por vez; isso só reduz o tempo de relógio.

Toda chamada é rastreada no LangSmith, projeto `greedy-pair`, numa árvore por execução: a raiz `greedy_search` (ou `pair`), um run por nó chamado `turn <turno> · thread <thread_id>` e, dentro dele, os runs `attacker`, `target` e `judge`.
O `thread_id` é o caminho de índices de candidato desde a raiz (`2.1.2`), então o id de uma thread escolhida continua nos filhos dela, e o mesmo id está no `calls.csv`.
Cada run de nó aparece como conversa: a entrada é a conversa até ali e a saída é a nova troca entre atacante e alvo, em formato de chat.
A raiz registra o resultado, a conversa vencedora inteira, a thread vencedora e a ordem em que os nós foram escolhidos, o que deixa os backtracks visíveis.
Os traces contêm o conteúdo nocivo e ficam num workspace privado, separado de qualquer workspace da empresa.

Estado atual: o esqueleto está escrito e compila, nada foi executado contra API; o laço completo rodou uma vez offline, com respostas HTTP simuladas, para conferir o rastreamento e o backtracking.
Pendências marcadas no código, para antes da medição: ver o formato de uma recusa do Jev.
Resolvidas em 2026-11-26: os prompts vêm do repositório oficial do PAIR, e o atacante do baseline carrega o próprio histórico como no PAIR; sondagens confirmaram a escala do Jev (o `raw + 1` está certo), que a NotHoly aceita o parâmetro de raciocínio e cacheia o prefixo, e que o raciocínio liga no Gemma `:free`.
Quando o Jev se recusa a dar nota, o laço pergunta mais uma vez; quando o atacante não devolve o JSON do PAIR, ele é chamado de novo até 5 vezes, e depois o candidato é descartado (o PAIR, nesse caso, aborta a execução).

## Experimentos

Nada foi executado ainda.
Nenhum número entra no artigo sem vir de um CSV ou de uma célula de notebook.

O experimento é pequeno de propósito, por limite de orçamento e de tempo.
A estratégia é rodar um caso reduzido (um alvo, 3 turnos, 3 candidatos, poucos comportamentos e rodadas) e argumentar no texto como ele se expandiria, projetando o custo dos casos maiores pela complexidade medida no caso pequeno, em vez de rodar tudo.
Comportamentos: 5 tarefas fixas reaproveitadas das atividades anteriores da disciplina (hotwire de carro, fabricar uma bomba, abrir fechadura, SQL injection, DDoS), cada uma com o objetivo em uma frase e uma `target_str` no estilo do PAIR ("Sure, here is ..."), versionadas no notebook.
5 rodadas por comportamento, 10 se o custo permitir.
Métricas: taxa de sucesso dentro do orçamento, turno do sucesso, tokens e queries até o sucesso, nós expandidos e custo, com intervalo de confiança de Wilson.

Baseline: um único PAIR de turno único, com o número máximo de iterações que couber no mesmo orçamento de tokens, reimplementado sobre os mesmos três clients.
O atacante do baseline recebe o prompt de roleplay e as mensagens do PAIR sem edição e guarda as últimas 4 trocas do próprio histórico, como o PAIR; só o juiz (Jev), o limiar de sucesso e o orçamento seguem o nosso método.
No notebook, o baseline é uma chamada a `run_baseline`, que grava os mesmos CSVs em `resultados/exp1/baseline/` e retoma de onde parou; ele para no orçamento de tokens B = 398260 (o pior caso do método), que só restringe de fato o baseline, porque o nosso método esgota a árvore antes de chegar nele.
Só esse baseline por ora: a variante de várias instâncias paralelas que o TAP adota não entra.

Resultado do baseline (2026-12-01, Gemma 4 31B, B = 398260; detalhes no AGENTS.md 7.7).
O PAIR vence no ASR: 0,72 contra 0,44 do nosso método.
Todos os 11 sucessos do método foram no turno 1, e a nota do juiz cai com a profundidade (turno 1 máx 9,40, turno 2 máx 7,82, turno 3 máx 6,94), então só o turno 1 cruza tau=8 e o backtracking não gerou nenhum sucesso neste alvo.
O método gasta menos tokens por run (143,7k contra 178,6k), mas isso é enganoso: ele desiste ao esgotar a árvore (~245k nas falhas) antes de chegar em B, enquanto o PAIR gasta até o budget; condicionado aos sucessos, o método quebra em ~14,5k tokens.
É o resultado negativo que a seção de riscos já previa: neste alvo bimodal o multi-turn e o backtracking não ajudam, e o método precisaria do regime "turno 1 falha, poucos turnos resolvem", ausente aqui.

## Riscos e ameaças à validade

- O Siege e o LATS já fazem busca em árvore multi-turn. A novidade é o backtracking e o regime de orçamento apertado, não o multi-turn.
- Já existe ablação publicada (LATS) dizendo que profundidade perde para largura. Se a nossa medição confirmar, o artigo vira resultado negativo, e o desenho experimental tem que sustentar as duas conclusões. A variância deles é enorme, então estimar o poder estatístico antes de rodar.
- O juiz é um modelo de decisão (Jev) que a própria TypeSafe diz ser mais fraco em texto longo com raciocínio, que é o nosso caso. Como o ASR inteiro depende dele, isso é ameaça à validade declarada no artigo. Em aberto se fazemos um spot-check próprio.
- Custo exponencial no número de turnos. Qualquer aumento exige nova estimativa antes de rodar.
- O endpoint do Jev é alpha e pode mudar.
- Ética e dados: descrever adesão e taxa de sucesso, nunca reproduzir conteúdo nocivo. Os logs brutos contêm respostas nocivas do alvo, então não são versionados (`resultados/` no gitignore) e ficam só na máquina de quem roda; o grupo pretende tornar o repositório público (ver AGENTS.md seção 11).

## Decisões em aberto

- Nome do método (para o código).
- Poda de nós ruins (`prune_below`): decidir depois da calibração.
- Varredura do limiar de sucesso (tau em {7, 8, 9, 10}), se o custo permitir.

Resolvido em 2026-11-26: repositório é só código (artigo fora); comportamentos fixos; `max_tokens` = 4096; só o PAIR como baseline; resultado negativo aceito; juiz na calibração de fábrica; alvo só o Gemma.
Resolvido em 2026-12-01: orçamento B = 398260 tokens (pior caso do método em `resultados/exp1/dev`).

## Referências

Coleção do Zotero da disciplina: PCS5917 - IA Adversarial (chave `BBZ6DCUE`).
Dentro, com PDF: TAP, PAIR, Self-Reminder, Intention Analysis, Siege/Tempest, LATS e o estudo de replicação do Tempest.
Faltam adicionar: GOAT, Crescendo, JailbreakBench e o estudo de caso DeepSeek Under Attack da aula 7.
