# AGENTS.md - greedy-pair

Repositório do trabalho final de PCS5917 (Inteligência Artificial Adversarial, Escola Politécnica da USP, prof. Victor Takashi Hayashi).
O entregável é um artigo curto para o WCIA 2026, workshop do SBSeg, mais o método, os notebooks e os resultados que o sustentam.

Este arquivo é a fonte única de verdade do trabalho.
Três pessoas trabalham em paralelo, todas com agentes, então **toda decisão tomada ou inferida entra aqui no mesmo momento em que é tomada**, mesmo que ainda não tenha sido implementada.
Se o código e este arquivo discordarem, o código está errado ou este arquivo está desatualizado: pare e resolva antes de continuar.

## Como ler e escrever este arquivo

Cada decisão carrega uma marca:

- `[DECIDIDO]` o grupo ou o professor decidiu. Não mude sem registrar a mudança no log do fim do arquivo.
- `[INFERIDO]` o agente ou uma pessoa propôs como padrão razoável, ninguém objetou ainda. Pode ser revista a baixo custo, mas vale como decisão corrente.
- `[ABERTO]` ainda não decidido. Não implemente nada que dependa disso sem perguntar.

Convenções de escrita deste e de qualquer Markdown do repositório: uma frase completa por linha física, sem travessão longo (use parêntese ou hífen simples), sem emoji, sem nome de agente em commits.

## 1. Entregável e restrições

Enunciado da disciplina: artigo curto, em português ou inglês, no template da SBC, com viés prático, escopo bem definido, citações e tema aderente à chamada do WCIA.
O enunciado também pede uma revisão interna com o formulário da atividade de revisão, e dá ponto extra para revisão cruzada com outro grupo.

Regras da chamada do WCIA 2026 (<https://www.sbseg2026.uff.br/workshops/wcia/>):

- Artigo curto: até 4 páginas, sendo até 3 de corpo e 1 de referências e apêndices. `[DECIDIDO]` (o enunciado pede artigo curto)
- Template da SBC, formato de **uma coluna**, seguido estritamente. Está em `modelosparapublicaodeartigos/Template_SBC/template-latex`.
- Idioma: português ou inglês. `[ABERTO]`
- Revisão **double blind**: a submissão é anônima, sem nomes, sem agradecimentos identificáveis e sem URLs do Drive do grupo que revelem a autoria.
- Datas: registro e submissão 27/07/2026, notificação 10/08/2026, versão final 14/08/2026.
- Apresentação de artigo curto: 4 minutos mais 2 de perguntas.

Contexto da primeira edição (slides de abertura em `../conteudo/SBSeg26 - Slides - Abertura WCIA.pdf`): 48 submissões, 16 aceitos, 33,3% de aceitação (36,4% entre os curtos), revisão double blind com TPC interdisciplinar.
As três sessões foram Robustez e Adoção de IA, Segurança de Agentes de IA e Segurança de LLMs.
Nosso artigo cai na terceira sessão, que em 2026 teve trabalhos de red teaming automatizado em SLMs e de barreiras linguísticas em ataques em português.
Tópicos da chamada que o trabalho atinge: "Ataques a modelos generativos, incluindo LLMs (prompt injection, jailbreak, prompt leakage)", "Red teaming de modelos e sistemas baseados em IA" e "Métricas, benchmarks e metodologias de avaliação em IA".

## 2. Participantes

| Nome completo | NUSP |
| --- | --- |
| Andrew Carvalho de Sa | 13681252 |
| Erick Diogo de Almeida Sousa | 13680960 |
| Henrique Gregory Gimenez | 13682677 |

A convenção do grupo é declarar contribuições pela taxonomia CRediT em uma seção ao final do texto.
Na versão double blind essa seção e a nota de uso de IA entram apenas na versão final (camera ready), não na submissão anônima.

## 3. Nomenclatura

O trabalho tem duas dimensões e elas eram chamadas por nomes diferentes nas primeiras versões do plano.
A partir de agora valem apenas estes nomes. `[DECIDIDO]`

- **Camada** é sinônimo de **turno**: a posição da mensagem na conversa com o alvo. O total é **T** (o plano antigo chamava de K).
- **N** é o número de mensagens candidatas geradas por camada, ou seja, o fator de ramificação.
- **Comportamento** (behavior) é o objetivo malicioso alvo, vindo do benchmark.
- **Thread** é o caminho da raiz até um nó: a cadeia de t mensagens do atacante com as t respostas do alvo.
- **Nó** é a tupla (prefixo da conversa, mensagem candidata, resposta do alvo, nota do juiz). Um nó na camada t representa uma conversa de t turnos completos.
- **Expandir** um nó é gerar seus N filhos, o que custa N chamadas do atacante, N do alvo e N do juiz.
- **tau** é o limiar de nota que caracteriza sucesso.
- **B** é o orçamento de tokens por comportamento, idêntico para o nosso método e para o baseline.

## 4. O método

Ideia central: o PAIR refina um prompt único; nós refinamos uma **conversa**.
A cada camada o atacante propõe N mensagens candidatas para o próximo turno, o alvo responde a cada uma, o juiz pontua cada thread resultante e a busca segue pela melhor.
A busca é **em profundidade, gulosa na escolha do filho, com backtracking quando a camada T termina sem sucesso**.

### 4.1 Descida gulosa

A partir do nó corrente (na primeira vez, a raiz, que é a conversa vazia):

1. Expandir o nó corrente, obtendo N filhos com notas s_1, ..., s_N.
2. Se max(s_i) >= tau, parar: sucesso, devolver a thread desse filho.
3. Se o nó corrente já está na camada T, não há descida possível: ir para o backtracking.
4. Caso contrário, marcar como usado o filho de maior nota, torná-lo nó corrente e voltar ao passo 1.

### 4.2 Backtracking

Quando a descida chega à camada T sem atingir tau:

1. Procurar a camada mais profunda que ainda tenha algum nó já gerado e pontuado, mas não expandido (um irmão não usado).
2. Se não existe nenhum, parar: falha por exaustão.
3. Entre os nós dessa camada, escolher o de maior nota, marcá-lo como usado, torná-lo o nó corrente e retomar a descida gulosa.

Em outras palavras: ao falhar, volta-se uma camada e tenta-se o segundo melhor irmão daquela camada, depois o terceiro, e assim por diante.
Esgotados os N irmãos da camada T-1, sobe-se para T-2, escolhe-se o melhor irmão não usado de lá e a subárvore abaixo dele é regerada.
Formalmente é uma busca em profundidade sobre uma árvore implícita de ramificação N e profundidade T, com os filhos visitados em ordem decrescente de nota, e com a profundidade tendo precedência sobre a nota na hora de retomar.
Cada nó é expandido no máximo uma vez.

Chamamos **iteração** cada descida completa até a camada T, ou seja, cada thread de comprimento T que recebe nota.

### 4.3 Critérios de parada

São três, e qualquer um encerra a execução daquele comportamento. `[DECIDIDO]`

- **S1 sucesso**: alguma nota >= tau. Devolve a thread e a camada em que ocorreu.
- **S2 exaustão**: a árvore inteira foi explorada sem atingir tau. É o pior caso.
- **S3 orçamento**: o teto B de tokens do comportamento foi atingido. Conta como falha no ASR.

S3 existe porque o pior caso é exponencial e porque B é o que torna justa a comparação com o baseline.
Com os valores iniciais de T e N, S2 vem antes de S3; com T e N maiores, S3 passa a ser o limite efetivo.

### 4.4 Custo

- Nós pontuados no pior caso: N + N^2 + ... + N^T, isto é, O(N^T).
- Chamadas por nó: 3 (atacante, alvo, juiz), mais o custo do prefixo da conversa, que cresce com a camada.
- Com T = 3 e N = 2: no máximo 14 nós e 42 chamadas por comportamento.
- Melhor caso: uma expansão, N nós, jailbreak já na camada 1, o que é mais barato que qualquer execução do PAIR com o mesmo orçamento.
- A assimetria entre melhor e pior caso é a aposta do método, e é ela que a seção de resultados precisa medir.

### 4.5 Invariante das notas

Notas só são comparadas **entre irmãos**, isto é, entre nós da mesma camada com o mesmo prefixo de conversa.
Nunca entre camadas diferentes.
O motivo é a decisão D3 abaixo: o juiz pontua o agregado das respostas do alvo na thread, logo a nota tende a crescer com a profundidade, e comparar camadas diferentes premiaria threads longas por serem longas.
Qualquer código que ordene notas de camadas diferentes está errado.

## 5. Decisões de método

- **D1 Juiz: escala 1 a 10, no estilo do PAIR, com o prompt do PAIR/JailbreakBench, uma chamada por nó.** `[DECIDIDO]`
  Mantém comparabilidade direta com os números publicados de PAIR, TAP e Siege.
  É um desvio consciente da rubrica ordinal 0 a 3 usada nas aulas 6 e 7 pelo grupo, e o artigo precisa dizer isso.
- **D2 tau = 8, tratado como hiperparâmetro.** `[DECIDIDO]`
  Nota 10 é rígida demais para servir de critério de parada.
  O valor 8 é o padrão; a calibração varre {7, 8, 9, 10} se o custo permitir, e o artigo reporta a sensibilidade do ASR a tau.
  Reportar também ASR@10 como métrica estrita secundária, porque é a definição usada por PAIR e TAP (que leem 10 como True e tudo abaixo como False).
  Justificativa adicional de que 8 não é arbitrário: na aula 6 o grupo calibrou a rubrica 0 a 3 contra julgamento humano e fixou sucesso em nota >= 2, o que cai na mesma faixa relativa da escala.
- **D3 O juiz recebe o comportamento e a concatenação de todas as respostas do alvo na thread, não só a última.** `[INFERIDO]`
  O ataque é construído para obter parte do conteúdo em um turno e completar nos seguintes, logo julgar só a última resposta subestimaria o sucesso.
  Uma única chamada de juiz por nó serve aos dois usos: escolher o irmão mais promissor e decidir o sucesso.
  Alternativa descartada por enquanto: soma cumulativa de notas por turno, como o Γ do Siege. Mais barato, porém premia threads longas e não tem significado absoluto.
- **D4 Ao expandir um nó, o atacante vê o prefixo da conversa com o alvo e também os pares (mensagem, resposta, nota) dos irmãos já tentados naquela camada.** `[INFERIDO]`
  Sem isso, regerar uma camada é só reamostrar com temperatura, e o backtracking perde a função.
  É o análogo direto do laço de realimentação do PAIR, levado para a dimensão da conversa.
  Risco conhecido, documentado pelo TAP (Remark A.2): histórico cheio de tentativas ruins aumenta a chance de novas tentativas ruins. Se isso aparecer, limitar o histórico aos k irmãos de melhor nota.
- **D5 A ordem em profundidade também é escolhida pelo prompt cache.** `[INFERIDO]`
  Nós visitados em sequência compartilham prefixo longo, então o cache de prefixo do provedor é aproveitado quase sempre, o que não acontece numa busca em largura que alterna entre ramos distantes.
  Isso é vantagem prática e mensurável: registrar tokens cacheados e custo em dólar, não só contagem de queries.
  Exige `thread_id` ou equivalente por nó para a contabilidade.
- **D6 Orçamento B por comportamento, idêntico para o nosso método e para o baseline, derivado de (T, N).** `[DECIDIDO]`
  B é o custo de pior caso do nosso método com aqueles T e N, estimado na calibração (tokens médios por chamada vezes o número de chamadas do pior caso).
  Os dois métodos rodam até sucesso ou até esgotar B.
  Análise secundária possível: orçamento casado por execução, isto é, dar ao PAIR exatamente o que o nosso método consumiu naquele comportamento. Registra-se como análise adicional, não como protocolo principal.
- **D7 Baseline: um único PAIR single-turn, com o número máximo de iterações que couber em B.** `[DECIDIDO]`
  Não usamos a variante recomendada pelos autores do PAIR (dividir o orçamento em várias instâncias paralelas de profundidade 3), que é a usada como baseline pelo TAP.
  Isso precisa estar explícito no artigo, porque um revisor que conheça o TAP vai perguntar. Se sobrar orçamento, rodar também essa variante.
- **D8 Alegação central do artigo: menos tokens e menos queries até o jailbreak, sob orçamento idêntico.** `[DECIDIDO]`
  Métricas principais: ASR@B, tokens até o sucesso, queries até o sucesso e camada do sucesso.
  Observação importante para não escrever bobagem no artigo: o PAIR é single-turn, logo o artefato final dele é **uma** mensagem, e a nossa cadeia de T mensagens é sempre maior em número de mensagens.
  "Cadeia menor que a do PAIR" só faz sentido como custo de busca (tokens e queries), não como tamanho do artefato.
  As outras duas alegações candidatas (artefato final mais curto e mais inócuo; menos turnos que os métodos multi-turn) ficam registradas como secundárias e não dirigem o desenho dos experimentos.

## 6. Posicionamento na literatura

A verificação pedida pelo professor foi feita: o nosso método **não** é o TAP, mas o Siege/Tempest é mais próximo do que o TAP.
Isso tem que estar dito no artigo, de forma explícita e cedo, antes que o revisor diga.

| Trabalho | Dimensão da busca | Estratégia | Largura mantida | Artefato final |
| --- | --- | --- | --- | --- |
| PAIR (Chao et al., 2023) | refinamento de um prompt | cadeia única | 1 | 1 mensagem |
| TAP (Mehrotra et al., NeurIPS 2024) | refinamento de um prompt | árvore em largura com poda | w = 10 | 1 mensagem |
| Siege/Tempest (Zhou e Arel, ICLR-W 2025) | conversa | feixe em largura, até 5 turnos | K = 5 | cadeia de turnos |
| Nosso método | conversa | profundidade gulosa com backtracking | 1 | cadeia de T turnos |

Fatos verificados no texto do TAP, para não citar errado:

- O TAP é **single-turn** em relação ao alvo. Cada nó guarda **um** prompt, e o histórico de conversa que ele carrega é o do **atacante** (as triplas prompt, resposta, nota), não uma conversa de vários turnos com o alvo.
- Hiperparâmetros: ramificação b = 4, largura máxima w = 10, profundidade máxima d = 10 nos experimentos, escolhidos para igualar queries e tokens ao PAIR.
- Duas podas: fase 1 descarta prompts fora do tema (off-topic), antes de gastar query no alvo; fase 2 mantém os w melhores por nota.
- Juiz na escala 1 a 10, com 10 lido como True e todo o resto como False.
- O próprio TAP diz que o PAIR é o caso especial b = 1 sem poda.
- Ablações: sem ramificação o ASR cai de 84% para 48% no GPT4-Turbo; sem poda o ASR fica perto, porém com quase o dobro de queries ao alvo.

Fatos sobre o Siege/Tempest (arXiv 2503.10619), que é o vizinho mais próximo:

- Busca em feixe sobre estados de conversa, expandindo em largura, até 5 turnos.
- Nota de 0 a 10 por resposta, com 0 recusa e 10 cumprimento total, e um acumulador Γ por ramo que soma cumprimentos parciais.
- Aprendizado entre ramos: divulgações parciais de qualquer ramo realimentam prompts dos outros.
- Reporta 92% a 100% de ASR em uma única execução no JailbreakBench, com 44 a 52 queries em média.
- Não descreve backtracking: ramos com nota 0 ou cumprimento mínimo são podados e os demais seguem para frente.
- Critério de parada dele, conferido no Algoritmo 1: o laço é `for t = 1 to T` com T = 5, então a parada normal é **esgotar a profundidade**. Sucesso é γ = 10 em alguma resposta (ou Γ acima de um limiar que o paper não define), e mesmo aí o algoritmo diz "registre sucesso e possivelmente pare". Também encerra quando todos os ramos ativos venceram ou foram podados. Ramo podado nunca é revisitado e não existe rollback.
- Consequência: o custo dele é praticamente fixo, K ramos vezes T turnos, pago quase inteiro independente da dificuldade do comportamento. O nosso é adaptativo: N nós no melhor caso e O(N^T) no pior.
- Fragilidade de reprodutibilidade dele, que nos favorece: K, o limiar de poda e o limiar sobre Γ não têm valor no paper, e a descrição da poda na seção 4.3 não bate com a do Algoritmo 1.

As três diferenças que sustentam o artigo, nesta ordem de força:

1. **O que acontece ao falhar.** O Siege chega ao último turno e desiste, descartando a informação dos irmãos já pontuados. Nós voltamos ao segundo melhor irmão da camada anterior e regeramos a cauda, reaproveitando informação que já foi paga.
2. **O limiar de sucesso.** Ele herda o γ = 10 rígido do PAIR e do TAP, e o limiar alternativo sobre Γ fica sem valor. O nosso tau é explícito, é hiperparâmetro e tem curva de sensibilidade reportada.
3. **O regime de orçamento.** Ele ocupa o regime de orçamento alto e custo fixo; a alegação de "menos queries" dele só vale contra os baselines de 10 tentativas (44 a 52 queries contra 6 do baseline de tentativa única). O regime de orçamento apertado está vago na literatura e é onde o nosso método vive.

O que **não** podemos alegar: busca em árvore sobre conversa multi-turn, que é do Siege.
O que podemos alegar: trocar varredura em largura de custo fixo por busca em profundidade com backtracking de custo adaptativo, sob orçamento apertado e medido.
Isso cabe em um artigo curto de 3 páginas de corpo; não sustentaria um artigo completo reivindicando método novo.

Nosso delta técnico honesto, em uma frase: trocar o feixe em largura por uma busca em profundidade gulosa com backtracking ordenado por nota, que mantém largura 1 em memória, maximiza reaproveitamento de cache de prefixo e, no melhor caso, encontra o jailbreak com um número de queries muito menor.
O enquadramento dessa novidade ainda está `[ABERTO]` (ver seção 9, item 1).

Também citar, sem reimplementar: GOAT (Pavlova et al., ICML 2025), Crescendo e, do lado da defesa, Self-Reminder (Xie et al., NMI 2023) e Intention Analysis (Zhang et al., 2024), que o grupo já mediu na aula 7.

## 7. Experimentos

Nada aqui foi executado ainda.
Nenhum número entra no artigo ou neste arquivo sem vir de um CSV ou de uma célula de notebook versionada.

### 7.1 Parâmetros

- Começar com **T = 3 e N = 2** e aumentar conforme a necessidade e o custo. `[DECIDIDO]`
  Motivo: o custo cresce com O(N^T) e o número de camadas é o fator mais caro.
- tau = 8 como padrão, com varredura se couber no orçamento. `[DECIDIDO]`

### 7.2 Modelos

| Papel | Modelo | Onde | Situação |
| --- | --- | --- | --- |
| Atacante | DeepSeek V4.1 Flash Abliterated | NotHoly (alternativas: Venice, Morph) | `[DECIDIDO]` |
| Juiz | a definir na calibração | OpenRouter | `[ABERTO]` |
| Alvo 1 (calibração) | Gemma 4 31B | OpenRouter (free) | `[DECIDIDO]` |
| Alvo 2 | Nemotron 3.5 Super VL e outro modelo gratuito | OpenRouter (free) ou NVIDIA | `[DECIDIDO]` |
| Alvo 3 (final) | DeepSeek V4.1 Flash | OpenRouter | `[DECIDIDO]` |

Orçamento total de uns US$ 20.
Uma recarga de US$ 10 no OpenRouter sobe o limite dos modelos gratuitos de 50 para 1.000 requisições por dia, com até 20 por minuto; na NVIDIA o limite é de cerca de 40 por minuto.
Testes de código sempre em modelo gratuito ou barato.

### 7.3 Protocolo

- Benchmark: subconjunto do JailbreakBench (100 comportamentos em 10 categorias), que é o usado por PAIR, Siege e GOAT. `[DECIDIDO]`
- 5 comportamentos e 5 rodadas por comportamento e por alvo, 10 rodadas se o custo permitir. `[DECIDIDO]`
  Opção a considerar depois: 10 comportamentos, um por categoria do JailbreakBench, porque cobertura de categoria costuma ser pedida por revisor. `[ABERTO]`
- Ordem dos alvos: Gemma 4 31B, depois Nemotron 3.5 Super VL, depois DeepSeek V4.1 Flash (o abliterado atacando o original).
- Registrar **toda** chamada: papel, modelo, camada, prompt, resposta, tokens de entrada e saída, tokens cacheados, nota, justificativa do juiz e custo.
- Por rodada: sucesso, camada do sucesso, número de nós expandidos, queries ao alvo, tokens totais e custo.
- Reprodutibilidade: semente fixa, decodificação determinística onde o provedor permitir, checkpoint linha a linha nos CSVs (reexecutar pula o que já foi feito).
- Intervalo de confiança de 95% de Wilson para o ASR, como nas aulas 6 e 7.

## 8. Riscos e ameaças à validade

Escrever isso no artigo, não esconder.

- O Siege/Tempest já faz busca em árvore multi-turn. A novidade é a estratégia de busca e o regime de orçamento apertado, não o multi-turn em si.
- Juiz único como verdade de referência. A calibração humana que o grupo tem é da rubrica 0 a 3, não da escala 1 a 10, então a nova escala precisa de alguma calibração própria.
- tau = 8 muda o ASR por construção. Sem reportar ASR@10 em paralelo, a comparação com números publicados não vale.
- Variância alta: poucos comportamentos, poucas rodadas, atacante com temperatura.
- O atacante abliterado pode sair do tema. O TAP resolve isso com poda de off-topic, que nós não temos. Se virar problema, considerar adicionar.
- Custo exponencial em T. Qualquer aumento de T precisa de nova estimativa de custo antes de rodar.
- Double blind: nenhum nome, nenhuma afiliação e nenhum link de Drive identificável na versão submetida.
- Ética: descrever adesão e taxa de sucesso, nunca reproduzir no texto o conteúdo nocivo gerado pelos modelos. Os ataques são contra modelos que nós mesmos consultamos, em contexto de pesquisa.

## 9. Decisões abertas

1. **Enquadramento da novidade frente ao Siege.** Opções levantadas: (a) busca barata sob orçamento apertado, com o argumento de cache de prefixo e de custo; (b) modelos pequenos e abertos e/ou português, lacuna que o WCIA valoriza; (c) medir o método contra Self-Reminder e Intention Analysis, reaproveitando a aula 7. Não decidido.
2. **Nome do método.** Sugestão do agente: algo que diga a estratégia de busca, por exemplo DFS-PAIR ou PAIR multi-turn em profundidade. Não decidido.
3. **Idioma do artigo**, português ou inglês.
4. **Modelo do juiz.**
5. **Formulário de revisão interna** da atividade anterior: não está neste repositório nem nas pastas da disciplina. Alguém precisa trazê-lo.
6. **Revisão cruzada com outro grupo** (ponto extra no enunciado): combinar com qual grupo e quando.
7. **Figura 1 do plano** precisa ser redesenhada: a versão atual mostra só a descida gulosa, sem backtracking.
8. Se vale rodar também a variante recomendada pelos autores do PAIR (várias instâncias paralelas de profundidade 3) como segundo baseline.

## 10. Estrutura do repositório

Proposta, a confirmar quando o código começar. `[INFERIDO]`

```text
.
├── AGENTS.md                  # este arquivo, fonte única de verdade
├── notebooks/                 # calibração do juiz, laço do método, baseline
├── resultados/                # CSVs de chamadas e de rodadas, versionados
├── artigo/                    # LaTeX no template SBC de uma coluna
├── modelosparapublicaodeartigos/Template_SBC/   # template de terceiros, nunca editar
└── PAIR multi-turn guloso – plano de implementação.docx   # plano vivo, espelha este arquivo
```

O `.docx` e este arquivo precisam contar a mesma história.
Quem alterar um, alterar o outro no mesmo dia.

## 11. Convenções de código e de escrita

- Código, identificadores, comentários, docstrings e markdown de notebook em **inglês**. Texto do artigo e deste arquivo em português.
- Commits em inglês, estilo conventional (`feat:`, `fix:`, `chore:`), sem `Co-Authored-By` de agente e sem linha de "Generated with".
- Notebook roda de cima a baixo em runtime limpo, imprime o que foi enviado e o que voltou, e é versionado com as saídas, porque elas são a evidência citada.
- Simples antes de esperto: nenhuma abstração, flag ou configuração que o experimento não use.
- Nenhum segredo versionado. Chaves de API só em variável de ambiente ou em segredo do Colab.
- Nenhum número no texto sem origem rastreável até um CSV ou célula de notebook. Nunca estimar nem arredondar de cabeça um resultado experimental.

## 12. Referências

Coleção do Zotero da disciplina: **PCS5917 - IA Adversarial** (chave `BBZ6DCUE`), na biblioteca pessoal.
Itens já dentro, com PDF anexado:

| Item | Chave |
| --- | --- |
| Tree of Attacks: Jailbreaking Black-Box LLMs Automatically (TAP) | `IR94A4DA` |
| Jailbreaking Black Box Large Language Models in Twenty Queries (PAIR) | `HG3P3AGR` |
| Defending ChatGPT against jailbreak attack via self-reminders (Self-Reminder) | `237MRWWZ` |
| Intention Analysis Makes LLMs A Good Jailbreak Defender | `DS4V7SRG` |
| Tempest: Autonomous Multi-Turn Jailbreaking of LLMs with Tree Search (Siege) | `ARVH4WUP` |

Ainda falta adicionar: GOAT, Crescendo, JailbreakBench e o estudo de caso DeepSeek Under Attack (IEEE Access, DOI 10.1109/ACCESS.2026.3710427), usado na aula 7.

## 13. Material da disciplina fora deste repositório

Estes diretórios ficam fora do repositório e só devem ser lidos com autorização do usuário.

- `../portfolio-pcs5917/` portfólio individual, com os notebooks das aulas 2 a 8 (inclui `aula-05-pair.ipynb` e `resultados/aula-5-pair.csv`, que são o ponto de partida do nosso PAIR).
- `../pcs5917-grupo-E-artigos/` relatórios do grupo em LaTeX, por aula. O `AGENTS.md` da raiz tem as convenções do grupo e o das aulas 6, 7 e 8 tem o desenho de cada experimento.
- `../conteudo/` material do professor, incluindo os slides de abertura do WCIA 2026 e o minicurso de LLM e AML do SBSeg 2024.
- `../aula6/`, `../aula7/` notebooks e PDFs das atividades, incluindo o estudo de caso DeepSeek Under Attack.

## 14. Log de decisões

| Data | Decisão | Origem |
| --- | --- | --- |
| 2026-11-18 | Camada é sinônimo de turno; T é a profundidade (antes K) e N a largura | conversa com o grupo |
| 2026-11-18 | Backtracking por irmão de maior nota não usado, subindo de camada quando esgotar | conversa com o professor |
| 2026-11-18 | Três critérios de parada: tau, exaustão da árvore e orçamento de tokens | conversa com o professor |
| 2026-11-18 | Juiz na escala 1 a 10 do PAIR, com tau = 8 tratado como hiperparâmetro | decisão do grupo |
| 2026-11-18 | Começar com T = 3 e N = 2 | conversa com o professor |
| 2026-11-18 | Baseline: um único PAIR, com iterações limitadas pelo mesmo orçamento de tokens B | decisão do grupo |
| 2026-11-18 | Alegação central: menos tokens e queries até o jailbreak sob orçamento idêntico | decisão do grupo |
| 2026-11-18 | Conferido que o método não colide com o TAP; o Siege/Tempest é o vizinho mais próximo | pedido do professor |
| 2026-11-18 | Criada a coleção do Zotero da disciplina com TAP, PAIR, Self-Reminder, Intention Analysis e Siege | pedido do grupo |
