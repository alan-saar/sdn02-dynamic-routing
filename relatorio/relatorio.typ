#import "modelo/IFES-DOC/ifes-doc.typ": *

#show: setup.with(
  title: "Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho em SDN",
  subtitle: "Avaliação Experimental de OSPF vs. ECMP e Reconvergência OpenFlow 1.3 com Ryu, NetworkX e Mininet",
  author: "Alan Saar & Leonardo Herkenhoff",
  course: "Redes de Computadores — PPCOMP",
  affiliation: "Instituto Federal do Espírito Santo — Campus Serra",
  date: "2026",
  show_cover: true,
  show_outline: true,
  code-decorations: true,
)

= Introdução e Objetivos Metodológicos

A arquitetura de *Redes Definidas por Software* (_Software-Defined Networking_ — SDN) desacopla o plano de controle do plano de dados, conferindo a um controlador logicamente centralizado a visão global da topologia e a programabilidade direta das tabelas de fluxos (_Flow Tables_) dos comutadores via protocolo aberto *OpenFlow 1.3*.

Enquanto a Parte 1 deste estudo estabeleceu a descoberta dinâmica de enlaces inter-switch via *LLDP* (`--observe-links`) e o mapeamento passivo de estações via *Gratuitous ARP*, esta Parte 2 evolui a base de descoberta para um ambiente experimental completo de *roteamento dinâmico multicaminho, resiliência estrutural a falhas de enlace e avaliação quantitativa de desempenho*.

Os objetivos científicos centrais desta etapa dividem-se em dois experimentos complementares, executados sobre duas topologias fixas com redundância — *Malha 2D (Torus 3×3)* e *Spine-Leaf (2 Spines × 6 Leafs)* — sob dois algoritmos de roteamento (*OSPF* e *ECMP*), totalizando *8 execuções experimentais*:

1. *Experimento 1 — Flow Completion Time (FCT) Clássico:* submeter a rede a estresse _todos-para-todos_ (_all-to-all_) com transferências TCP simultâneas de blocos fixos de 5 MB via `iperf`, mensurando o tempo total de conclusão de fluxos e a distribuição de carga entre os switches sem injeção de falhas.
2. *Experimento 2 — Reação a Falhas e Convergência de Vazão:* derrubar intencionalmente um enlace físico de núcleo no meio do pico de vazão agregada ($t = 12,0 " s"$) por meio da API do Mininet (`net.configLinkStatus(..., 'down')`), avaliando a capacidade do controlador de reagir via `EventOFPPortStatus`, expurgar fluxos rompidos (`OFPFC_DELETE`) e reconvergir o tráfego por rotas alternativas sem perda definitiva de conexões.

#box-info(title: "Repositório Público no GitHub")[
  Todo o código-fonte comentado do controlador Ryu (`topo_discover.py`), do script experimental Mininet (`fctmain.py`), da suíte de 41 testes unitários (`tests/`), dos scripts de orquestração (`run_experiments.sh`), da geração de gráficos (`plot_results.py`, `export_topology_graph.py`) e dos artefatos brutos coletados (`resultados/`) está disponível publicamente em:

  #link("https://github.com/alan-saar/sdn02-dynamic-routing")[`https://github.com/alan-saar/sdn02-dynamic-routing`]
]

---

= Arquitetura do Controlador SDN (Ryu + NetworkX)

O controlador foi implementado em `topo_discover.py` operando estritamente em *OpenFlow 1.3* (`ofproto_v1_3`) sobre Python 3.9 isolado (`.venv-ryu`), comunicando-se via TCP (`127.0.0.1:6633`) com os switches _Open vSwitch_ (OVS) do Mininet.

== Modelagem em Grafo Direcionado (`nx.DiGraph`)

A partir dos eventos de topologia disparados pelo módulo `ryu.topology.switches` (`EventSwitchEnter`, `EventSwitchLeave`, `EventLinkAdd` e `EventLinkDelete`), o controlador mantém em memória um *grafo direcionado* $G = (V, E)$ via `networkx.DiGraph()`:

- *Vértices ($V$):* identificadores únicos (_Datapath IDs_ — DPIDs) dos switches ativos.
- *Arestas direcionadas ($(u, v) in E$):* cada cabo físico entre os switches $u$ e $v$ gera duas arestas opostas, armazenando os atributos `port` (porta física de saída no switch $u$) e `dst_port` (porta física de chegada no switch $v$).

A escolha de um grafo *direcionado* é indispensável no OpenFlow: um mesmo enlace físico quase sempre utiliza numerações de porta distintas em cada extremidade (ex.: `s1` porta `2` $arrow.l.r$ `s2` porta `1`). Ao percorrer uma rota calculada $[s_1, s_4, s_5]$, a expressão `self.graph[u][v]['port']` fornece em $O(1)$ o número exato da porta física para a ação `OFPActionOutput`.

Simultaneamente, o controlador mantém o conjunto `self.inter_switch_ports` com todos os pares `(dpid, port_no)` descobertos via LLDP. A distinção entre *portas de tronco* (inter-switch) e *portas de borda* (switch-host) impede que pacotes transitando pelo núcleo corrompam o mapeamento de hosts (`self.hosts`) e viabiliza a resolução ARP livre de loops.

== Algoritmos de Roteamento: OSPF vs. ECMP

Na função `find_route(switch_in, switch_out, method)`, o controlador utiliza a visão global do grafo para selecionar a rota entre o switch de origem e o switch de destino:

- *OSPF (`method="ospf"`):* invoca `nx.shortest_path(self.graph, source, target)`, devolvendo o *primeiro menor caminho* encontrado por busca em largura (BFS). Em topologias com múltiplos caminhos de custo idêntico, esse comportamento tende a concentrar múltiplos fluxos em um mesmo enlace/switch de núcleo.
- *ECMP (`method="ecmp"`):* enumera todos os caminhos mínimos via `nx.all_shortest_paths(...)` e aplica `get_route_ecmp(switch_in, switch_out, paths)`:

```python
def get_route_ecmp(switch_in, switch_out, paths):
    paths_list = list(paths) if paths else []
    path = None
    if paths_list:
        key = f"{switch_in}->{switch_out}".encode("utf-8")
        hash_val = zlib.crc32(key)
        choice = hash_val % len(paths_list)
        path = sorted(paths_list)[choice]
    return path
```

#box-def(title: "Decisões Técnicas no Balanceamento ECMP")[
  Três cuidados asseguram rigor científico e estabilidade TCP no `get_route_ecmp`:
  1. *Hash inteiro determinístico (`zlib.crc32`):* ao contrário da função `hash()` nativa do Python para strings — cuja semente varia entre execuções (`PYTHONHASHSEED`) — e da soma simples `switch_in + switch_out` — sujeita a colisões triviais como $1+4 = 2+3$ —, o `CRC32` sobre `"origem->destino"` é determinístico, não-comutativo e reprodutível.
  2. *Ordenação canônica (`sorted(paths_list)`):* garante que a mesma chave escolha sempre o mesmo caminho independentemente da ordem assíncrona em que os quadros LLDP foram descobertos.
  3. *Preservação de ordem TCP:* fixar a rota por par `(switch_in, switch_out)` evita que pacotes do mesmo fluxo TCP cheguem fora de ordem no destino, o que dispararia retransmissões espúrias e reduziria a janela de congestionamento.
]

== Hierarquia da Flow Table, ARP Proxy sem Loops e `install_path()`

Durante o handshake OpenFlow 1.3 (`EventOFPSwitchFeatures`), cada switch recebe duas regras permanentes na Tabela 0, posteriormente complementadas pelas regras dinâmicas de encaminhamento IPv4:

#styled-table(
  headers: ("Prioridade", "Match OpenFlow 1.3", "Ação", "Função no Plano de Controle/Dados"),
  col-widths: (1.2fr, 2.3fr, 1.8fr, 3.1fr),
  rows: (
    ([`0` (Table-Miss)], [Vazio (wildcard)], [`OFPP_CONTROLLER` (`NO_BUFFER`)], [Desvia o 1º pacote de fluxos desconhecidos ao controlador.]),
    ([`10` (ARP)], [`eth_type = 0x0806`], [`OFPP_CONTROLLER` (`NO_BUFFER`)], [Intercepta ARP para descoberta de hosts e resolução sem loops.]),
    ([`20` (IPv4)], [`eth_type = 0x0800`, `ipv4_src`, `ipv4_dst`], [`OFPActionOutput(out_port)`], [Encaminha o fluxo integralmente no kernel OVS (_line rate_).]),
  ),
)

Como tanto a Malha Torus 3×3 quanto o Spine-Leaf possuem *ciclos físicos*, um flooding tradicional (`OFPP_FLOOD`) causaria tempestades de broadcast, enquanto o _Spanning Tree Protocol_ (STP) bloquearia justamente os caminhos redundantes necessários ao ECMP. A solução adotada combina *ARP Proxy* (quando `ip_dst` já está em `self.hosts`, o controlador fabrica e entrega o `ARP_REPLY` direto ao solicitante) com *flood exclusivo em portas de borda* (quando `ip_dst` ainda não foi descoberto no primeiro `pingAll`, o `ARP_REQUEST` é enviado apenas por portas que _não_ pertencem a `self.inter_switch_ports`, tornando matematicamente impossível formar loops).

Ao receber o primeiro pacote IPv4 de um fluxo (`_handle_ipv4`), o controlador:
1. Calcula a rota de ida (`find_route(src_dpid, dst_dpid)`) e invoca `install_path()`, que grava as regras de prioridade 20 em *ordem reversa* (do último switch até o primeiro) para eliminar condições de corrida (_race conditions_) em saltos intermediários.
2. Instala proativamente também a rota de volta (`dst_ip -> src_ip`), eliminando um segundo `Packet-In` na resposta (`ICMP Echo Reply` ou `TCP SYN-ACK`).
3. Despacha o pacote original por `OFPPacketOut` na porta do primeiro salto, evitando perda do primeiro segmento TCP.

== Tolerância a Falhas em Tempo Real (`EventOFPPortStatus` + `OFPFC_DELETE`)

A detecção de quedas baseada apenas em timeout de pacotes LLDP (`EventLinkDelete`) pode levar vários segundos. Para obter convergência sub-segundo no Experimento 2, o controlador trata diretamente o evento `EventOFPPortStatus`:

1. Ao detectar `OFPPR_DELETE`, `OFPPC_PORT_DOWN` ou `OFPPS_LINK_DOWN`, marca a porta em `self.down_ports` (blindando `_sync_graph_links()` contra qualquer cache LLDP obsoleto) e remove *atomicamente ambos os sentidos* $(u, v)$ e $(v, u)$ de `self.graph`.
2. Consulta o registro `self.installed_flows` — mantido por `install_path()` — para localizar todos os fluxos que atravessavam o enlace rompido ${u, v}$ e envia `delete_flow()` (`OFPFC_DELETE`, `table_id=0`, `out_group=OFPG_ANY`, `match=OFPMatch(eth_type=0x0800, ipv4_src=..., ipv4_dst=...)`) para *todos os switches da rota antiga*, incluindo *switches a montante* que não tocam diretamente o cabo caído (evitando loops de retorno como `s4 <-> s1` no Spine-Leaf).
3. Como `OFPFC_DELETE` filtra especificamente `eth_type=0x0800`, as regras *Table-Miss (prioridade 0)*, *ARP (prioridade 10)* e todos os *fluxos saudáveis* em outros enlaces permanecem 100% intactos. No pacote seguinte de cada fluxo interrompido, o switch aciona Table-Miss e o Ryu instala instantaneamente a nova rota alternativa.

---

= Metodologia Experimental e Topologias Fixas

A bancada experimental foi consolidada no script Mininet único `fctmain.py`, parametrizado conforme a especificação:

```bash
sudo python3 fctmain.py --topology <torus|spineleaf> --routing <ospf|ecmp> --exp <1|2>
```

== Topologias Avaliadas

As Figuras 1 e 2 ilustram as duas topologias fixas modeladas no script e renderizadas via `export_topology_graph.py`, destacando em vermelho tracejado o enlace físico derrubado no Experimento 2.

#figure(
  image("img/topo_torus3x3_networkx.png", width: 82%),
  caption: [Topologia 1 — Malha 2D (Torus 3×3): 9 switches OVS (`s1`–`s9`), 9 hosts (`h1`–`h9`), grau 4 regular (18 enlaces físicos = 36 direcionados), diâmetro 2 e falha no enlace central `s4 ↔ s5`.],
)

#figure(
  image("img/topo_spineleaf_networkx.png", width: 88%),
  caption: [Topologia 2 — Spine-Leaf: 2 switches Spine (`s1`, `s2`), 6 switches Leaf (`s3`–`s8`), 6 hosts (`h3`–`h8`) em grafo bipartido completo (12 enlaces físicos = 24 direcionados) e falha em `s3 ↔ s1`.],
)

== Parâmetros de Emulação e Coleta de Dados

#styled-table(
  headers: ("Parâmetro Experimental", "Configuração Adotada", "Justificativa Metodológica"),
  col-widths: (2.0fr, 2.2fr, 3.5fr),
  rows: (
    ([Largura de banda (núcleo)], [`TCLink(bw=5.0)` Mbps], [Simula gargalos mensuráveis no núcleo; evita que 5 MB terminem em ~2 ms em RAM.]),
    ([Largura de banda (host)], [`TCLink(bw=20.0)` Mbps (4× núcleo)], [Impede que a NIC do host vire gargalo, isolando a eficiência real do tecido de switches.]),
    ([Pilha IPv6], [Desativada via `sysctl`], [Elimina tráfego NDP/mDNS de controle e garante medição exclusiva do tráfego IPv4.]),
    ([Aquecimento inicial], [Convergência LLDP + `net.pingAll()`], [Garante 100% do grafo descoberto e rotas base instaladas com 0,0% de perda antes do estresse.]),
    ([Estresse _all-to-all_], [`iperf` v2.2.1 (`-n 5M`, porta 5001)], [72 fluxos TCP simultâneos no Torus 3×3 (360 MB); 30 fluxos no Spine-Leaf (150 MB).]),
    ([Monitoramento passivo], [`bwm-ng -o csv -u bits -T rate -t 500 -a 2`], [Amostragem a cada 500 ms direto de `/proc/net/dev`; `-a 2` preserva interfaces caídas no Exp. 2.]),
    ([Injeção de falha (Exp. 2)], [`net.configLinkStatus(..., 'down')` em $t = 12,0 " s"$], [Injetada no platô de pico de vazão de todos os 4 cenários, registrando timestamp Unix exato.]),
  ),
)

Para obter a vazão encaminhada de cada switch `sX` sem contagem dupla, o script `plot_results.py` soma a taxa de saída (`bits_out/s`, coluna 16 do CSV do `bwm-ng`) de todas as interfaces físicas virtuais `sX-ethY` pertencentes ao switch em janelas de $0,5 " s"$ — já que cada quadro comutado entra por uma porta e sai por outra exatamente uma vez.

---

= Resultados e Discussão — Experimento 1 (FCT Clássico)

Todas as 4 rodadas do Experimento 1 concluíram *100% dos fluxos sem nenhuma falha* (`72/72` no Torus 3×3 e `30/30` no Spine-Leaf). A Tabela abaixo e a Figura 3 consolidam os tempos totais e médios de conclusão de fluxos.

#styled-table(
  headers: ("Cenário (Exp. 1)", "Fluxos Concluídos", "FCT Total (s)", "FCT Médio / Fluxo (s)", "Redução ECMP vs. OSPF"),
  col-widths: (2.0fr, 1.4fr, 1.3fr, 1.5fr, 1.8fr),
  rows: (
    ([Torus 3×3 — OSPF], [72 / 72 (0 falhos)], [57,803 s], [26,156 s], [Referência (baseline)]),
    ([Torus 3×3 — ECMP], [72 / 72 (0 falhos)], [*50,889 s*], [*23,604 s*], [*-12,0%* total (-9,8% médio)]),
    ([Spine-Leaf — OSPF], [30 / 30 (0 falhos)], [70,285 s], [41,000 s], [Referência (baseline)]),
    ([Spine-Leaf — ECMP], [30 / 30 (0 falhos)], [*45,006 s*], [*24,348 s*], [*-36,0%* total (-40,6% médio)]),
  ),
)

#figure(
  image("img/fct_exp1_barras.png", width: 88%),
  caption: [Experimento 1 — Comparação do tempo total de conclusão de fluxos (FCT) entre OSPF e ECMP nas topologias Torus 3×3 e Spine-Leaf (blocos de 5 MB _all-to-all_).],
)

== Distribuição de Carga por Switch — Spine-Leaf (OSPF vs. ECMP)

As Figuras 4 e 5 expõem visualmente a causa raiz da diferença dramática de *36,0%* no FCT do datacenter Spine-Leaf:

- *Sob OSPF (Figura 4):* o algoritmo de primeiro menor caminho direciona todos os 30 pares Leaf $arrow.r$ Leaf exclusivamente pelo Spine `s1` (vazão média de *18,1 Mbps* ao longo da janela ativa), enquanto o Spine `s2` permanece rigorosamente ocioso em *0,0 Mbps* durante toda a execução. Como consequência, cada switch Leaf fica estrangulado em seu único uplink ativo de 5 Mbps (média de apenas ~6,0 Mbps por Leaf), estendendo o FCT total para *70,285 s*.
- *Sob ECMP (Figura 5):* a função de hash `CRC32` divide exatamente *15 fluxos para `s1` e 15 fluxos para `s2`*, equilibrando perfeitamente os dois Spines em *13,9 Mbps* e *14,2 Mbps* médios respectivamente. Cada Leaf passa a aproveitar simultaneamente ambos os uplinks (saltando de ~6,0 Mbps para *9,3–9,5 Mbps* médios, ganho superior a +55%), derrubando o FCT total para *45,006 s*.

#figure(
  image("img/throughput_spineleaf_ospf_exp1.png", width: 96%),
  caption: [Experimento 1 — Vazão por switch ao longo do tempo na topologia Spine-Leaf sob OSPF: saturação total no Spine `s1` e completa ociosidade do Spine `s2` (0,0 Mbps).],
)

#figure(
  image("img/throughput_spineleaf_ecmp_exp1.png", width: 96%),
  caption: [Experimento 1 — Vazão por switch ao longo do tempo na topologia Spine-Leaf sob ECMP: balanceamento simétrico entre os Spines `s1` e `s2` reduzindo o FCT em 36,0%.],
)

== Distribuição de Carga por Switch — Torus 3×3 (OSPF vs. ECMP)

As Figuras 6 e 7 mostram o comportamento na Malha 2D (Torus 3×3) com 72 fluxos simultâneos:

- *Por que o ganho no Torus 3×3 (-12,0%) é menor do que no Spine-Leaf (-36,0%)?* No Torus 3×3, exatamente metade dos 72 pares ordenados (36 pares) são *vizinhos diretos a 1 salto*, onde existe apenas um menor caminho único — logo, OSPF e ECMP produzem a mesma rota para esses 36 fluxos. Apenas os outros 36 pares (diagonais a 2 saltos) possuem 2 menores caminhos alternativos disponíveis para balanceamento.
- Ainda assim, o impacto sobre os gargalos internos é nítido: sob *OSPF (Figura 6)*, a busca em largura concentra rotas na linha superior da grade (`s1`–`s3` com média de *17,2–17,8 Mbps*) enquanto a linha inferior (`s7`–`s9`) opera subutilizada em *11,6–11,9 Mbps* (amplitude de *6,2 Mbps*), elevando o FCT para *57,803 s*. Sob *ECMP (Figura 7)*, os 36 pares diagonais são divididos exatamente 18/18 entre os dois menores caminhos, reduzindo a dispersão entre switches (*15,2–18,8 Mbps*, amplitude de *3,6 Mbps*) e concluindo todos os 72 fluxos em *50,889 s*.

#figure(
  image("img/throughput_torus_ospf_exp1.png", width: 96%),
  caption: [Experimento 1 — Vazão por switch ao longo do tempo no Torus 3×3 sob OSPF: assimetria entre a fileira superior (`s1`–`s3`) e inferior (`s7`–`s9`).],
)

#figure(
  image("img/throughput_torus_ecmp_exp1.png", width: 96%),
  caption: [Experimento 1 — Vazão por switch ao longo do tempo no Torus 3×3 sob ECMP: maior homogeneidade de carga entre os 9 switches e redução de 12,0% no FCT total.],
)

---

= Resultados e Discussão — Experimento 2 (Reação a Falhas)

No Experimento 2, o enlace físico especificado foi derrubado exatamente em $t approx 12,03 " s"$ durante o pico de tráfego. Em *todas as 4 combinações*, a rede reagiu automaticamente via `EventOFPPortStatus` + `OFPFC_DELETE` e concluiu *100% dos fluxos sem nenhuma conexão abortada* (`72/72` e `30/30`).

#styled-table(
  headers: ("Cenário (Exp. 2)", "Enlace Derrubado", "Instante da Falha", "Fluxos Concluídos", "FCT Exp. 2 (s)", "Variação vs. Exp. 1"),
  col-widths: (1.9fr, 1.2fr, 1.2fr, 1.4fr, 1.2fr, 1.5fr),
  rows: (
    ([Torus 3×3 — OSPF], [`s4 ↔ s5`], [12,03 s], [72 / 72 (0 falhos)], [60,948 s], [+5,4% (+3,15 s)]),
    ([Torus 3×3 — ECMP], [`s4 ↔ s5`], [12,03 s], [72 / 72 (0 falhos)], [44,981 s], [-11,6% (-5,91 s)]),
    ([Spine-Leaf — OSPF], [`s3 ↔ s1`], [12,03 s], [30 / 30 (0 falhos)], [56,867 s], [-19,1% (-13,42 s)]),
    ([Spine-Leaf — ECMP], [`s3 ↔ s1`], [12,02 s], [30 / 30 (0 falhos)], [63,065 s], [+40,1% (+18,06 s)]),
  ),
)

== Convergência e Fenômeno Contra-Intuitivo no Spine-Leaf (Figuras 8 e 9)

As Figuras 8 e 9 evidenciam de maneira cristalina o instante da queda em $t = 12,03 " s"$ e revelam um resultado acadêmico notável:

- *Spine-Leaf + OSPF (Figura 8):* antes de $t = 12,03 " s"$, `s1` concentrava ~*20,5 Mbps* enquanto `s2` carregava apenas ~*4,8 Mbps* (um único Leaf cuja descoberta LLDP ordenou `s2` antes de `s1`). No exato instante da queda de `s3 ↔ s1`, a vazão de `s1` sofre queda abrupta (*19,8 $arrow.r$ 12,7 Mbps* em 0,5 s) e a de `s3` cai momentaneamente (*11,5 $arrow.r$ 6,4 Mbps*). Imediatamente, o `OFPFC_DELETE` expurga os fluxos rompidos (inclusive nos switches a montante `s4`–`s8`) e o tráfego de `s3` migra para o Spine `s2`, cuja curva *mais que dobra instantaneamente (4,7 $arrow.r$ 10,7 Mbps)*, com `s3` recuperando-se até *9,7 Mbps* já em $t = 14,0 " s"$.
  - *Por que o FCT do OSPF caiu de 70,29 s (Exp. 1) para 56,87 s (Exp. 2)?* Porque a falha quebrou o gargalo patológico do OSPF em `s1`, forçando os fluxos de `s3` a ocuparem capacidade previamente ociosa em `s2` — um "balanceamento acidental" induzido pela própria falha!
- *Spine-Leaf + ECMP (Figura 9):* diferentemente do OSPF, a rede ECMP já operava em equilíbrio ótimo (`s1` $approx$ 17,2 Mbps e `s2` $approx$ 17,7 Mbps) antes de $t = 12,02 " s"$. Ao perder `s3 ↔ s1`, o Leaf `s3` perde *50% de sua capacidade de uplink* (caindo de 10,8 para 5,9 Mbps) e precisa desviar todos os seus 10 fluxos pelo único cabo restante (`s3 ↔ s2`), sobrecarregando `s2` (~18,5 Mbps) e elevando o FCT total de 45,01 s para *63,07 s*. Ainda assim, a convergência ocorre em menos de 1 segundo e todos os 30 fluxos completam com sucesso.

#figure(
  image("img/throughput_spineleaf_ospf_exp2.png", width: 96%),
  caption: [Experimento 2 — Spine-Leaf sob OSPF: queda abrupta de `s1` e salto imediato de `s2` (4,7 → 10,7 Mbps) logo após o corte de `s3 ↔ s1` em $t = 12,03 " s"$.],
)

#figure(
  image("img/throughput_spineleaf_ecmp_exp2.png", width: 96%),
  caption: [Experimento 2 — Spine-Leaf sob ECMP: migração dos 7 fluxos rompidos de `s1` para `s2` em $t = 12,02 " s"$, mantendo continuidade de 100% das conexões TCP.],
)

== Convergência via Fechamento em Anel no Torus 3×3 (Figuras 10 e 11)

No Torus 3×3, a queda do enlace central `s4 ↔ s5` em $t = 12,03 " s"$ interrompe o caminho direto de 1 salto entre `s4` e `s5` e os fluxos diagonais que cruzavam essa aresta. Graças à topologia em anel fechado da fileira intermediária (`s4 — s5 — s6 — s4`), o controlador recalcula imediatamente a rota alternativa `s4 → s6 → s5` (apenas 2 saltos):

- *Sob OSPF (Figura 10):* em $t = 12,5 " s"$ observa-se a queda simultânea de `s4` (26,1 $arrow.r$ 20,1 Mbps) e `s5` (25,5 $arrow.r$ 20,6 Mbps), seguida por rápida estabilização em ~20 Mbps e leve acréscimo de +5,4% no FCT total (*60,948 s* vs. 57,803 s no Exp. 1) devido ao aumento de 1 para 2 saltos nos fluxos desviados.
- *Sob ECMP (Figura 11):* nota-se com clareza o papel do switch de desvio no anel: enquanto `s4` cai bruscamente em $t = 12,5 " s"$ (30,7 $arrow.r$ 19,9 Mbps), o switch *`s6` (curva verde-turquesa)* absorve o tráfego redirecionado do anel e sobe de *23,8 para 27,4 Mbps* entre $t = 13,0 " s"$ e $16,0 " s"$, sustentando a vazão agregada da rede com recuperação suave de `s4` e `s5` (~22 Mbps) e conclusão em *44,981 s* (combinando a redistribuição pós-limpeza `OFPFC_DELETE` e a dinâmica do controle de congestionamento TCP CUBIC).

#figure(
  image("img/throughput_torus_ospf_exp2.png", width: 96%),
  caption: [Experimento 2 — Torus 3×3 sob OSPF: queda de `s4` e `s5` em $t = 12,03 " s"$ após corte de `s4 ↔ s5` e estabilização contínua até a conclusão de todos os 72 fluxos.],
)

#figure(
  image("img/throughput_torus_ecmp_exp2.png", width: 96%),
  caption: [Experimento 2 — Torus 3×3 sob ECMP: queda em `s4`/`s5` em $t = 12,03 " s"$ seguida pelo aumento de vazão em `s6` (desvio pelo anel `s4 → s6 → s5`), evidenciando rápida reconvergência.],
)

---

= Validação Automatizada e Conclusão

Para assegurar confiabilidade antes e durante a coleta científica, o desenvolvimento seguiu uma cadência incremental orientada a testes (TDD):

- *41 testes unitários automatizados (`unittest` em `.venv-ryu`, executados em ~0,4 s):* cobrem `get_route_ecmp` e o grafo `nx.DiGraph` (`tests/test_routing.py`, 18 testes), `install_path` em ordem reversa e ARP Proxy sem loops (`tests/test_forwarding.py`, 9 testes), reação a `EventOFPPortStatus` + `OFPFC_DELETE` em switches a montante e blindagem `self.down_ports` (`tests/test_failover.py`, 5 testes), além da CLI e integridade matemática das topologias no `fctmain.py` (`tests/test_fctmain.py`, 9 testes).
- *Validação RED $arrow.r$ GREEN no Mininet real (`tests/test_mininet_connectivity.py`):* antes da implementação de `EventOFPPortStatus` + `OFPFC_DELETE`, a queda de `s4 ↔ s5` reproduziu explicitamente 100% de perda de pacotes com a regra obsoleta presa na Flow Table do OVS (_efeito buraco negro_); após a implementação, todas as 4 combinações (`torus`/`spineleaf` $times$ `ospf`/`ecmp`) atingiram *0% de perda pós-falha*.

#box-tip(title: "Síntese das Conclusões")[
  1. *Superioridade do ECMP em redes multipath:* em topologias simétricas de datacenter (Spine-Leaf), o balanceamento determinístico via hash reduziu o FCT total em *36,0%* (de 70,29 s para 45,01 s) ao eliminar a ociosidade do segundo Spine. No Torus 3×3, onde 50% dos fluxos possuem caminhos alternativos de 2 saltos, o ECMP reduziu o FCT em *12,0%* e homogeneizou a carga entre os 9 switches.
  2. *Eficiência da recuperação SDN via `EventOFPPortStatus` + `OFPFC_DELETE`:* a reação direta a eventos de porta combinada à limpeza cirúrgica de fluxos em toda a rota afetada (incluindo switches a montante) garantiu convergência sub-segundo e *100% de taxa de conclusão de fluxos* nos 4 cenários de falha do Experimento 2, sem derrubar conexões saudáveis.
  3. *Interação entre falha e topologia:* no Spine-Leaf sob OSPF, a queda de um enlace de núcleo produziu o efeito contra-intuitivo de melhorar o FCT (-19,1%) por quebrar o gargalo único em `s1` e ativar o Spine ocioso `s2`, reforçando a importância de avaliar conjuntamente algoritmo de roteamento, topologia e distribuição temporal de vazão.
]
