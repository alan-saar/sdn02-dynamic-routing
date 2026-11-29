# Guia de Execução dos Testes — Trabalho SDN 02

Este guia reúne todos os pré-requisitos, comandos e saídas esperadas para executar os testes automatizados do projeto (unitários em memória e integração real com **Mininet + Open vSwitch + Ryu**).

---

## 1. Pré-requisitos do Ambiente (Arch Linux)

### 1.1. Ambiente virtual do Ryu (`.venv-ryu`)
Os testes unitários e o controlador `topo_discover.py` rodam em Python 3.9 isolado (gerenciado via `uv`). Caso ainda não tenha criado `.venv-ryu`:

```bash
uv venv --python 3.9 .venv-ryu
uv pip install --python .venv-ryu/bin/python "setuptools<58" wheel
uv pip install --python .venv-ryu/bin/python --no-build-isolation \
    "eventlet==0.30.2" "dnspython<2.0.0" "ryu==4.34" networkx
```

Valide o ambiente:
```bash
.venv-ryu/bin/ryu-manager --version
# Esperado: ryu-manager 4.34
```

### 1.2. Serviços do Open vSwitch (obrigatório para testes no Mininet)
No Arch Linux, o serviço `ovs-vswitchd` pode estar parado após reiniciar a máquina. Antes de rodar qualquer teste com Mininet, inicie o banco e o daemon do Open vSwitch:

```bash
sudo systemctl start ovsdb-server ovs-vswitchd
```

> **Opcional:** para iniciar automaticamente com o sistema operacional:
> ```bash
> sudo systemctl enable --now ovs-vswitchd
> ```

Verifique se estão ativos:
```bash
sudo systemctl status ovsdb-server ovs-vswitchd --no-pager
sudo ovs-vsctl show
```

### 1.3. Ferramentas de Estresse e Monitoramento (`iperf` e `bwm-ng`)
Necessárias para executar os experimentos completos via `fctmain.py` (Passo 7):

```bash
sudo pacman -S iperf bwm-ng
```

Valide que ambas estão disponíveis no `PATH`:
```bash
iperf -v
bwm-ng -V
```

---

## 2. Testes Unitários (Sem `sudo`, Sem Mininet)

Os testes unitários rodam integralmente em memória usando `.venv-ryu/bin/python` e o módulo padrão `unittest`:

* **`tests/test_routing.py` (18 testes):** valida `get_route_ecmp()`, sincronização do `nx.DiGraph` (portas assimétricas, remoção de enlaces/switches), casos de borda de `find_route()`, OSPF vs. ECMP e desvio no grafo nas topologias **Spine-Leaf** e **Torus 3×3**.
* **`tests/test_forwarding.py` (9 testes):** usa `FakeDatapath` + parser oficial `ofproto_v1_3_parser` para validar `install_path()` em ordem reversa, match `(ipv4_src, ipv4_dst)`, aprendizado seguro em portas de borda, ARP Proxy, flood sem loops em portas de borda, instalação bidirecional IPv4 e descarte de LLDP/IPv6.
* **`tests/test_failover.py` (5 testes):** valida `delete_flow()` (campos obrigatórios OpenFlow 1.3 `OFPFC_DELETE` e `OFPG_ANY`), limpeza cirúrgica em switches a montante preservando fluxos saudáveis no Spine-Leaf (`s3 <-> s1`), reconvergência pelo anel no Torus 3×3 (`s4 <-> s5` → `[4, 6, 5]`) e blindagem `self.down_ports` contra cache LLDP obsoleto.
* **`tests/test_fctmain.py` (9 testes):** valida `parse_args()` (CLI obrigatória e defaults científicos), `get_topology_spec()` (integridade matemática do Torus 3×3 e Spine-Leaf via NetworkX), `build_bwm_ng_command()`, `summarize_flow_results()` e simulação completa de `run_all_to_all_iperf()` nos Experimentos 1 e 2.

### Rodar todos os testes unitários (41 testes)
```bash
.venv-ryu/bin/python -m unittest discover -s tests -v
```

### Rodar apenas uma suíte específica
```bash
# Apenas grafo e roteamento (Passo 1)
.venv-ryu/bin/python -m unittest tests/test_routing.py -v

# Apenas install_path, ARP Proxy e encaminhamento IPv4 (Passo 3)
.venv-ryu/bin/python -m unittest tests/test_forwarding.py -v

# Apenas tolerância a falhas: EventOFPPortStatus + OFPFC_DELETE (Passo 5)
.venv-ryu/bin/python -m unittest tests/test_failover.py -v

# Apenas script experimental fctmain.py (Passo 7)
.venv-ryu/bin/python -m unittest tests/test_fctmain.py -v
```

**Resultado esperado:** `Ran 41 tests in ~0.4s — OK`.

---

## 3. Testes de Integração Real no Mininet + Ryu (Com `sudo`)

O script `tests/test_mininet_connectivity.py` automatiza todo o ciclo:
1. Limpa resíduos anteriores do Mininet (`cleanup()`).
2. Sobe o controlador real `.venv-ryu/bin/ryu-manager --observe-links topo_discover.py` com `ROUTING_METHOD=<ospf|ecmp>`.
3. Instancia no Mininet a topologia escolhida (`spineleaf` ou `torus`) com switches OpenFlow 1.3 e desabilita IPv6.
4. Aguarda a convergência completa do grafo NetworkX via LLDP (`8 nós / 24 arestas` no Spine-Leaf; `9 nós / 36 arestas` no Torus 3×3).
5. Executa a **Fase 1** (`net.pingAll()` + contagem real de fluxos via `ovs-ofctl dump-flows`) e, opcionalmente, a **Fase 2** (`--test-failover`, derrubando o enlace do Experimento 2).
6. Encerra o Mininet e o Ryu de forma limpa ao final.

### 3.1. Fase 1 — Conectividade Normal e Comparação OSPF vs. ECMP (Valida Passo 3)

```bash
# Spine-Leaf com OSPF (tende a concentrar fluxos em um único Spine)
sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ospf

# Spine-Leaf com ECMP (distribuição exata 15/15 entre s1 e s2)
sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ecmp

# Torus 3x3 com OSPF ou ECMP (180 regras IPv4 nos 9 switches)
sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ospf
sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ecmp
```

**Resultados esperados na Fase 1:**
* `Grafo direcionado NetworkX 100% descoberto via LLDP!`
* `Perda total no pingAll: 0.0%` (sem tempestade de broadcast em topologias com ciclos).
* **Spine-Leaf:**
  * **OSPF:** forte desbalanceamento nos Spines (ex.: `s1: 25 | s2: 5` ou `30 | 0`, variando conforme a ordem de chegada dos pacotes LLDP).
  * **ECMP:** balanceamento determinístico exato `s1: 15 | s2: 15` (imune à ordem de chegada LLDP graças ao `sorted()` + `CRC32`).
* **Torus 3×3:** total exato de `180` regras IPv4 nos 9 switches (`36 pares × 2 switches` nos 1-salto + `36 pares × 3 switches` nos 2-saltos).

### 3.2. Fase 2 — Teste de Queda de Enlace (`--test-failover`)

Derruba o enlace oficial do Experimento 2 (`s4 <-> s5` no Torus 3×3; `s3 <-> s1` no Spine-Leaf) e testa imediatamente a conectividade pós-falha:

```bash
# Torus 3x3: derruba s4 <-> s5 e testa h4 <-> h5
sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ospf --test-failover
sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ecmp --test-failover

# Spine-Leaf: derruba s3 <-> s1 e testa h3 -> h4..h8
sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ospf --test-failover
sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ecmp --test-failover
```

**Comportamento esperado na Fase 2 (com Passo 5 implementado):**
* **PASSA (GREEN)** com `0%` de perda pós-falha em **todas** as 4 combinações (`torus`/`spineleaf` × `ospf`/`ecmp`), comprovando a remoção do enlace no grafo, a limpeza imediata de fluxos rompidos via `OFPFC_DELETE` e o recálculo automático de rotas alternativas.
  * *(Historicamente, antes do commit do Passo 5, este mesmo comando falhava em RED com `100%` de perda e regra obsoleta presa no OVS — fluxo TDD completo.)*

---

## 4. Execução do Script Experimental Completo (`fctmain.py`)

O script `fctmain.py` (Passo 7) executa a bancada científica completa com **TCLink** (`5 Mbps` nos enlaces inter-switch e `20 Mbps` no acesso dos hosts), `bwm-ng` em background (CSV a cada 500 ms com `-a 2`), estresse *all-to-all* com `iperf` e injeção cronometrada de falha no Experimento 2.

### 4.1. Smoke Test Rápido (validação em ~5–10s antes da bateria oficial)
Use blocos menores (`--size 1M`) e uma pasta temporária (`--output-dir /tmp/smoke_sdn`) para validar rapidamente o pipeline completo:

```bash
# Experimento 1 (FCT rápido) — Spine-Leaf + ECMP
sudo python3 fctmain.py --topology spineleaf --routing ecmp --exp 1 --size 1M --output-dir /tmp/smoke_sdn

# Experimento 2 (Falha rápida em t=3s) — Torus 3x3 + OSPF
sudo python3 fctmain.py --topology torus --routing ospf --exp 2 --size 1M --fail-time 3 --output-dir /tmp/smoke_sdn
```

### 4.2. Bateria Automatizada das 8 Execuções (`run_experiments.sh`)
O script `run_experiments.sh` orquestra automaticamente todos os **8 cenários** (`2 topologias × 2 roteamentos × 2 experimentos`), verifica `.venv-ryu`, `iperf`, `bwm-ng` e Open vSwitch, e imprime uma tabela comparativa final de FCT:

```bash
# Validação rápida das 8 rodadas (~1–2 min, bloco 1M, falha 3s, saída em /tmp/smoke_sdn)
./run_experiments.sh --smoke

# Coleta OFICIAL completa das 8 rodadas (~5–6 min, bloco 5M, falha 12s, saída em resultados/)
./run_experiments.sh
```

### 4.3. Execuções Individuais Oficiais (Bloco padrão `5M`, falha padrão em `12s`)
Exemplos da interface oficial exigida no enunciado (salva artefatos em `resultados/`):

```bash
# Experimento 1 (FCT Clássico)
sudo python3 fctmain.py --topology torus --routing ospf --exp 1
sudo python3 fctmain.py --topology torus --routing ecmp --exp 1
sudo python3 fctmain.py --topology spineleaf --routing ospf --exp 1
sudo python3 fctmain.py --topology spineleaf --routing ecmp --exp 1

# Experimento 2 (Reação a Falhas: s4<->s5 no Torus; s3<->s1 no Spine-Leaf)
sudo python3 fctmain.py --topology torus --routing ospf --exp 2
sudo python3 fctmain.py --topology torus --routing ecmp --exp 2
sudo python3 fctmain.py --topology spineleaf --routing ospf --exp 2
sudo python3 fctmain.py --topology spineleaf --routing ecmp --exp 2
```

> **Modo com controlador externo (opcional):** se preferir subir o Ryu manualmente em outro terminal (`ROUTING_METHOD=ecmp .venv-ryu/bin/ryu-manager --observe-links topo_discover.py`), o `fctmain.py` detecta automaticamente a porta `6633` aberta (ou pode ser forçado com `--external-controller`).

### 4.4. Artefatos Gerados por Cenário (`resultados/`)
Para cada execução `<topologia>_<roteamento>_exp<1|2>`:
* `resultados/bwm_<cenário>.csv`: série temporal do `bwm-ng` (colunas 0=timestamp Unix, 1=interface `sX-ethY`, 2–4=`bytes/s`, 16–18=`bits/s`).
* `resultados/summary_<cenário>.json`: resumo estruturado contendo `fct_seconds`, FCT individual de cada fluxo (`per_flow_fct`), `fail_unix_ts`/`fail_elapsed_s` (no Exp. 2) e o mapa `switch_interfaces` (`{"s1": ["s1-eth1", ...], ...}`).
* `resultados/ryu_<cenário>.log`: log completo do controlador Ryu daquela execução.

Inspeção rápida do resumo gerado:
```bash
cat resultados/summary_spineleaf_ecmp_exp1.json | head -n 30
head -n 10 resultados/bwm_spineleaf_ecmp_exp1.csv
```

---

## 5. Inspeção de Logs e Solução de Problemas

* **Log completo do Ryu da última execução do Mininet:**
  ```bash
  cat /tmp/ryu_mininet_test.log
  ```
* **Erro `unix:/run/openvswitch/db.sock: database connection failed`:**
  Os daemons do Open vSwitch estão parados. Execute `sudo systemctl start ovsdb-server ovs-vswitchd`.
* **Resíduos de uma execução interrompida com `Ctrl+C`:**
  ```bash
  sudo mn -c
  ```
* **Aviso `egrep: warning: egrep is obsolescent; using grep -E`:**
  É um aviso inofensivo emitido internamente pelo script `mn -c` / `cleanup()` do próprio Mininet em sistemas com GNU grep recente e não afeta os testes.
