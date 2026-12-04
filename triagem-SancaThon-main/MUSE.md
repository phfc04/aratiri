MUSE.md — Contexto permanente do projeto Triagem

Este arquivo é a memória do projeto para o agente de código. Leia-o inteiro antes de qualquer tarefa. Se algo aqui conflitar com um pedido pontual do usuário, o pedido pontual vence, mas avise o conflito. Mantenha a seção "Estado atual" atualizada ao fim de cada etapa.

1. O que é

Triagem é um agente de diagnóstico para equipamentos de TI descartados (servidores, discos, PCs corporativos). Roda numa máquina que será baixada (Linux live USB), lê o hardware, avalia a saúde de cada componente e emite um passaporte da máquina: veredito por peça (reusar inteira, revender componente ou reciclar material), estimativa de valor em R$ e massa de material desviada em kg. Os dados alimentam um dashboard em tempo real.

Problema: datacenters e TI corporativa renovam hardware em lotes. A triagem do que reusar, revender ou reciclar é manual, lenta, sem inventário nem critério padronizado. Sem diagnóstico, equipamento aproveitável vira sucata, e o risco de vazamento de dados cresce quando o descarte é mal documentado.

Cliente-alvo: operações de TI de datacenters e empresas de ITAD (gestão de ativos de TI descartados).

Contexto da competição: SancaThon 2026 (SIEEL/EESC-USP), tema valorização de resíduos industriais. A banca avalia apresentação, diferencial tecnológico e criatividade, aplicabilidade, negócio e continuidade. Evento presencial em 17 e 18/10/2026; pitch de 3 minutos mais 5 de perguntas. O ponto fraco da equipe é aplicabilidade e viabilidade, então tudo o que for medido e demonstrável vale mais que o que for prometido.

2. Escopo
Dentro do MVP
Agente coletor (/agent, Python 3, Linux, root): CPU, RAM, placa-mãe, discos e SMART via smartctl -j, lsblk -J, dmidecode, lshw -json.
Motor de veredito (/engine): regras transparentes em YAML; cada veredito carrega a regra que o gerou.
API (/api, FastAPI): ingestão, consulta e stream em tempo real (SSE ou WebSocket).
Dashboard (dentro do site existente): máquinas ao vivo, saúde por componente, veredito por peça, passaporte, contador de kg desviados.
Cronometragem: registro do tempo de triagem manual contra o do agente. É o indicador de impacto medido.
Fora do MVP (próximos passos, só no pitch)
Apagamento de dados (nwipe, NIST 800-88) e qualquer escrita em disco.
Leitura via IPMI/Redfish.
CO₂ (só kg de material, salvo fator de emissão com fonte fornecido pelo usuário).
Limitações assumidas (devem aparecer no pitch e no README)
Testado em computadores comuns, não em servidores de datacenter. A base técnica (smartctl, dmidecode) é a mesma, mas isso é hipótese a validar em piloto.
Escopo restrito a equipamento que inicializa. Máquina que não liga recebe veredito "reciclar material" sem diagnóstico.
3. Regras inegociáveis
Segurança e privacidade
O agente é somente leitura: nunca lê o conteúdo de arquivos nem escreve em disco. Só metadados de hardware.
Único teste ativo permitido: smartctl -t short, não destrutivo, apenas com a flag explícita --active-tests.
Opção --anonymize faz hash de números de série e hostname. Dados de máquinas reais de terceiros não entram no repositório sem anonimização.
Nunca commitar credenciais, tokens ou .env. Só .env.example.
Honestidade dos dados
Todo registro tem source: "real" | "simulated", e o dashboard exibe essa marca.
Valores em R$ são estimativas: guardar price_source e collected_at por faixa de preço em data/prices.csv. Sem preço cadastrado, mostrar "sem preço", nunca um número inventado.
O card de escala (projeção para N máquinas) é rotulado como projeção.
O modo --mock usa fixtures baseadas em saídas reais de smartctl -j. Não fabricar estruturas de JSON sem ter certeza de que existem; peça uma saída real ao usuário.
Não declarar algo funcionando sem ter rodado. Ao fim de cada etapa, dizer o que foi testado de verdade e o que não foi.
Linguagem do produto
Evitar "substituir mão de obra". Usar: diagnóstico na origem, antes de o equipamento virar descarte sem critério.
Escopo se chama "equipamento que inicializa".
4. Fatos e hipóteses (para textos, README e slides)

Verificados:

O Decreto 10.240/2020 cobre apenas eletroeletrônicos de uso doméstico; uso não doméstico e grandes geradores ficam fora (art. 5º). Logo, o descarte corporativo não tem a mesma camada de logística reversa. Não citar esse decreto como se cobrisse datacenters.
O Decreto 11.413/2023 criou certificados de crédito de logística reversa baseados em massa equivalente devolvida ao ciclo produtivo e revogou o Recicla+. Não citar o Recicla+.
LGPD art. 16: eliminação dos dados ao término do tratamento. NIST 800-88 define níveis de sanitização de mídias; ISO/IEC 27001 pede descarte seguro documentado.

A confirmar antes de usar: PNRS (Lei 12.305/2010) e plano de gerenciamento de resíduos dos geradores industriais; se a maioria do hardware retirado em renovações de datacenter ainda inicializa.

Hipóteses (rotular como hipótese): o passaporte, medido em kg, pode virar dado auditável para quem precisa comprovar metas de logística reversa. Não existe integração com nenhuma gestora.

5. Repositório
/agent        coletor Python (+ requirements.txt)
/engine       regras de veredito (YAML) + código
/api          FastAPI
/site         site existente (HTML, JSON, assets); manter como está
/data         banco e dados do projeto
/docs         BMC, Value Proposition Canvas, roteiro do pitch, DECISIONS.md
README.md     o que é, como rodar, GIF ou print da demo
.env.example  variáveis de ambiente, sem valores reais
.gitignore
MUSE.md       este arquivo
Site existente e banco de dados
O projeto já tem um site com base de dados: [PREENCHER: stack, onde roda, tipo de banco, como subir localmente].
Inspecionar antes de alterar. Não reestruturar nem reescrever nada existente sem avisar.
A API de ingestão grava no banco existente ou numa tabela nova ao lado, com migração. O dashboard é uma página nova no site, reaproveitando o estilo atual.
Banco no repositório: SQLite ou JSON pequeno (poucos MB) pode ser versionado em /data, sem segredos. Banco hospedado ou com credenciais: commitar apenas snapshot sanitizado (schema + dados de exemplo) e documentar a restauração no README. Arquivos acima de ~50 MB não entram sem perguntar.
GitHub
Rodar gh auth status. Se não autenticado, parar e pedir autenticação ao usuário.
Se já existe repositório do projeto (a entrega parcial de 13/10 foi via GitHub), usar esse. Confirmar com git remote -v e perguntar antes de criar outro.
Repositório novo: gh repo create [NOME] --private --source=. --remote=origin. Criar privado; o usuário decide tornar público e adicionar jurados como colaboradores.
Commits pequenos, um por entrega funcional, mensagens descritivas. Sem force push.
6. Convenções
Código e identificadores em inglês; textos para o usuário e documentação em português.
Python 3 com tipagem onde for barato; dependências fixadas em requirements.txt.
Regras de veredito ficam em YAML, nunca embutidas no código.
Decisões não bloqueantes: assumir e registrar em docs/DECISIONS.md. Só perguntar quando bloquear.
Comandos de execução: [PREENCHER após a primeira etapa: como rodar agente, API e site].
7. Definição de pronto

O usuário espeta o agente numa máquina física e, em menos de 2 minutos, ela aparece no dashboard com veredito por peça, marcada como real. O README explica como reproduzir e lista as limitações da seção 2.

8. Ordem de trabalho
Repositório e inspeção do site.
Agente lendo uma máquina real e imprimindo JSON.
API e gravação no banco.
Motor de veredito.
Dashboard ao vivo.
Cronometragem.
README com demo.
9. Estado atual

Atualizar ao fim de cada etapa: o que está pronto, o que foi testado de verdade, o que falta.

Repositório: [não iniciado]
Agente: [não iniciado]
API: [não iniciado]
Motor de veredito: [não iniciado]
Dashboard: [não iniciado]
Cronometragem: [não iniciado]
Preços (data/prices.csv): [vazio; o usuário coleta anúncios reais]