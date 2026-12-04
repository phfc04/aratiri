# Triagem · protótipo (Aratiri · SancaThon 2026)

Diagnóstico de hardware descartado + sanitização + passaporte da máquina, com painel ao vivo.

- `triagem.py`: o script. Comandos `verificar` (confere ferramentas), `scan` (diagnostica), `sanitizar` (apaga dados) e
  `painel` (serve o painel).
- `painel.html`: o painel (um único arquivo). Os cards se preenchem ao vivo.
- `precos.json`: preços, limites e fatores de CO2, com a origem de cada item (`_origem`, `_referencias`).
  **Só o preço da RAM DDR4 tem fonte; o resto é exemplo.**

Mantenha os três arquivos na mesma pasta. Python 3.8+ (só biblioteca padrão), Linux.

## No Windows, sem pendrive (o jeito mais fácil)

Abra o PowerShell **como administrador** (sem admin funciona, mas sem horas de uso, desgaste dos discos e
capacidade da bateria), entre na pasta `site` e rode:

```
python triagem.py scan --painel
```

O navegador abre o painel e o cartão da máquina se preenche ao vivo. O terminal mostra a barra de progresso e o
tempo de cada etapa (leva cerca de 30 s). Ctrl+C encerra o painel. Os passaportes ficam em `site/dados/`, que não
vai para o git (tem números de série).

Limites no Windows: a saúde dos discos vem do que o Windows expõe (status de falha prevista e contadores de
confiabilidade), não do SMART completo; não há memtester nem stress-ng (os testes básicos em Python rodam); e a
sanitização não roda (só no Linux pelo pendrive).

## Como rodar

0. Antes de tudo, confira o ambiente. O comando lista o que falta e mostra o `apt-get install` pronto:

   ```
   sudo python3 triagem.py verificar
   ```

1. No notebook da apresentação, abra o painel:

   ```
   python3 triagem.py painel --aberto
   ```

   O comando mostra o endereço, por exemplo `http://192.168.0.10:8000`. Abra no navegador.

2. Na máquina descartada (Linux pelo pendrive, na mesma rede):

   ```
   sudo python3 triagem.py scan --enviar http://192.168.0.10:8000 --rotulo LOTE01-007
   ```

   O card aparece no painel e se preenche: inventário, saúde, veredito. O passaporte fica em `dados/<id>.json`.

3. Para apagar os discos e registrar a sanitização (**destrutivo**, veja a seção abaixo):

   ```
   sudo python3 triagem.py sanitizar --passaporte dados/<id>.json --disco /dev/sdb --enviar http://192.168.0.10:8000
   ```

Para testar no mesmo computador: `painel` em um terminal e `scan --enviar http://127.0.0.1:8000` em outro.

### Sem hardware à mão

- Abra `painel.html` e clique em **Demonstração**: três máquinas **simuladas** (etiqueta "Simulado"). A primeira
  também mostra uma sanitização simulada.
- **Carregar JSON** (ou arrastar o arquivo para a tela) abre passaportes já gerados, sem servidor.

## Sanitização (NIST SP 800-88 Rev. 1)

**Apaga dados de forma irreversível.** Travas do comando:

- Sem `--executar`, só simula e mostra o plano. Nada é escrito.
- Exige digitar `APAGAR /dev/sdb` (ou passar `--confirmacao "APAGAR /dev/sdb"`) e espera 3 s antes de começar.
- Recusa disco que contém o sistema em uso (raiz, boot, mídia live), disco com partição montada, disco que
  não consta no passaporte e qualquer coisa que não seja dispositivo de bloco. Exige root.

Métodos (`--metodo auto|clear|purge`; padrão `auto`):

| Disco | `auto` faz | Categoria NIST |
|---|---|---|
| HDD | sobrescrita com zeros, 1 passagem | Clear |
| SSD SATA | ATA Secure Erase (`hdparm`); se não der, sobrescrita | Purge (ou Clear) |
| NVMe | `nvme format --ses=1` (`nvme-cli`); se não der, sobrescrita | Purge (ou Clear) |

Depois de apagar, o script **verifica por amostragem** (bordas do disco + blocos aleatórios; `--verificar-tudo`
lê o disco inteiro) comparando com as amostras lidas antes. Para Clear, as amostras precisam estar zeradas; para
Purge, os blocos que tinham dados precisam ter mudado.

Resultado por disco: `concluida`, `parcial` ou `falhou`.

- **Sobrescrita em SSD/NVMe fica `parcial`:** ela não garante apagar todas as células (over-provisioning, blocos
  realocados). O veredito do disco passa a "reciclar" (refazer com Purge ou destruir fisicamente).
- `falhou`: veredito "reciclar" até refazer ou destruir.
- Disco `concluida`: o veredito passa a "Sanitizado e verificado: pronto para revenda".

O registro vai para o passaporte e para `dados/certificados/` (`.txt` legível e `.json`, com SHA-256 do registro).

**Limites que você deve dizer à banca:**
- **O Purge (hdparm e nvme-cli) não foi testado em hardware real.** Só a sobrescrita (Clear) e a verificação foram
  testadas, em arquivos. Teste primeiro em um disco descartável antes de qualquer demonstração.
- O registro **não é uma certificação**: o processo não foi validado por terceiro e o arquivo não é assinado
  (só tem hash de integridade). O painel mostra "Processo ainda não validado por terceiro".
- Clear não alcança áreas ocultas (HPA/DCO) nem setores já realocados. Discos com criptografia própria
  (SED) e dispositivos USB com adaptadores podem exigir métodos específicos.

## Ferramentas opcionais (instale na imagem de boot)

O script usa o que encontrar e registra no passaporte o que não conseguiu testar.

| Ferramenta | Pacote (Debian/Ubuntu) | Para quê |
|---|---|---|
| `dmidecode` | dmidecode | módulos de RAM (tipo, tamanho, fabricante) |
| `smartctl` | smartmontools | saúde dos discos (SMART, desgaste de SSD/NVMe) |
| `memtester` | memtester | teste de RAM rigoroso (`--memtest MB`, padrão 128) |
| `stress-ng` | stress-ng | teste de estresse de CPU com verificação (`--cpu-teste SEG`, padrão 10) |
| `hdparm` | hdparm | ATA Secure Erase (Purge de SATA) |
| `nvme` | nvme-cli | NVMe Format (Purge de NVMe) |
| `lspci` | pciutils | GPUs |
| `nvidia-smi` | driver NVIDIA | teste básico de GPUs NVIDIA |
| `ipmitool` | ipmitool | sensores da placa de servidor |

Rode como root (`sudo`) para a leitura completa.

## O que o scan faz hoje

- **Inventário:** CPU, RAM (por módulo, com root), discos, GPU, placa-mãe e bateria.
- **Saúde:**
  - discos: SMART (falha, setores pendentes ou realocados, desgaste, horas de uso);
  - RAM: `memtester`; sem ele, um teste básico em Python (padrões fixos e dados por endereço), **menos
    rigoroso**, registrado como tal e sem nota;
  - CPU: `stress-ng` com verificação; sem ele, carga de cálculo determinística em todos os núcleos comparando os
    resultados (**teste básico**, não substitui stress-ng ou Prime95), mais temperatura;
  - GPU (nvidia-smi), bateria (capacidade) e placa-mãe (Redfish, se informado, senão IPMI).
  - **Redfish** (somente leitura): `--redfish https://IP-DA-BMC --redfish-usuario admin --redfish-inseguro`, com a senha
    na variável de ambiente `REDFISH_SENHA` (não vai na linha de comando). Lê a saúde do sistema, dos processadores,
    das memórias e dos discos reportada pela BMC. Se a BMC não responder, o scan registra "não testado" e segue.
- **Veredito por peça:** reusar, revender, reciclar ou testar antes, com valor em R$ pelas premissas do
  `precos.json`; e um destino para a máquina: reusar inteira, desmontar e separar, ou pendente de testes.
- **Passaporte em JSON**, enviado ao painel a cada etapa.

## Preços e CO2: o que tem fonte e o que não tem

Em `precos.json`, `_origem` marca cada item como `referencia` (tem fonte) ou `exemplo` (não tem). O painel lista na
tela quais itens ainda são exemplo.

- **Só um preço tem fonte:** RAM DDR4 usada de servidor, R$ 38 por GB (um anúncio da Kabum, 16 GB DDR4-2666 ECC
  retirada de servidor, R$ 611,10, consultado em 16/10/2026). É **um** anúncio de varejo: serve como teto de
  revenda, não como o que uma recicladora ou ITAD paga. O mercado de memória está caro em 2026.
- **O resto é exemplo** (DDR3, DDR5, SSD, HDD, CPU, GPU, bateria, valor de material reciclado) e, por isso, pode estar
  bem errado. Os preços de SSD que encontrei eram de produto novo, não usado.
- **`fator_repasse`** (parcela do preço de revenda que o cliente recupera) está em 1,0, que é só um teto. O valor
  real só sai de conversas com empresas de ITAD.
- **CO2 evitado** agora é calculado como **faixa**, só para **RAM e discos** reutilizados: RAM 63 a 65 g/GB, SSD 6,21
  a 160 g/GB (25 vezes de diferença entre estudos), HDD 1,33 a 7,11 g/GB. As fontes estão em `_fontes_co2`. É carbono
  da **fabricação**; "evitado" supõe que a peça reutilizada evita fabricar uma nova, o que é uma hipótese, não uma
  medição. CPU, GPU e placa-mãe ficam de fora.

Para calibrar: reúna de 5 a 10 preços de usados por item (anúncios e, melhor, cotações de ITAD), troque os valores
`exemplo` e mude o item para `referencia` em `_origem`, com a fonte em `_referencias`.

## O que foi verificado e o que não foi

Verificado neste ambiente (uma máquina virtual, sem DMI nem discos físicos):

- Os nomes dos pacotes `apt` da tabela de ferramentas existem e instalam.
- Os parâmetros usados existem nas versões instaladas: `nvme format --ses --force` (nvme-cli 2.8) e os comandos de
  segurança do `hdparm` v9.65 (`--user-master`, `--security-set-pass`, `--security-erase`,
  `--security-erase-enhanced`, `--security-disable`).
- `memtester` e `stress-ng` rodam de verdade e o script interpreta o resultado certo; o `smartctl` sem disco físico
  falha sem derrubar o scan.
- Clear, verificação e travas da sanitização, em arquivos descartáveis.
- Redfish, contra uma **BMC simulada** (com autenticação): cenários OK, alerta em DIMM, disco crítico, sistema
  crítico, senha errada e BMC fora do ar.

**Não verificado (precisa de hardware real):**

- Leitura de SMART, dmidecode e GPU em máquinas físicas, e ATA Secure Erase e NVMe Format num disco real.
- Redfish em BMCs reais: os fabricantes diferem, então pode precisar de ajustes.
- GPU que não seja NVIDIA fica "não testada".

## O que ainda NÃO está resolvido

- **Preços:** falta base de preços de usados (acima).
- **Purge sem teste em hardware real** e sem validação de terceiro (seção de sanitização).
- Sem integração com marketplaces.

## Segurança e privacidade

- `scan` e `painel` só leem informações. Só `sanitizar --executar` escreve nos discos.
- O passaporte inclui números de série quando legíveis. Trate os JSON e certificados como dados da empresa cliente.
- `--aberto` faz o painel aceitar envios de qualquer dispositivo da rede: use só em rede de confiança.

## Formato do passaporte (resumo)

```
id, rotulo, host, iniciado_em, atualizado_em, etapa (inventario|saude|veredito|concluido), progresso,
sistema {fabricante, modelo, serial, virtual, ...},
componentes [ {tipo, descricao, detalhes, saude {status, nota, testes[]}, veredito {destino, motivo, valor_estimado_brl}} ],
destino_maquina {destino, motivo},
totais {valor_recuperavel_brl, valor_material_brl, co2_evitado_kg {min, max, escopo}, pecas{...}},
premissas {aviso, exemplos[], referencias[]},
sanitizacao {status (nao_executada|em_andamento|parcial|concluida|falhou), padrao, validado,
             discos[ {dispositivo, categoria, metodo, verificacao{...}, resultado, integridade_sha256, ...} ]}
```

## Próximos passos técnicos sugeridos

1. Rodar `verificar` e `scan` em 2 ou 3 máquinas reais; testar `sanitizar` (Purge e Clear) em discos descartáveis: HDD, SSD SATA e NVMe.
2. Montar a imagem de boot (Linux live com as ferramentas acima e o `triagem.py`) e testar em 2 ou 3 máquinas.
3. Trocar as premissas de exemplo por preços reais de usados (conversas com ITAD e cotações).
4. Validação do processo de sanitização por terceiro, se a meta for emitir certificado.
