# SDN Dynamic Routing & Fault Tolerance — Mininet & Ryu

```text
 ▄▄▄▄▄▄▄▄▄▄▄  ▄▄▄▄▄▄▄▄▄▄   ▄▄        ▄
▐░░░░░░░░░░░▌▐░░░░░░░░░░▌ ▐░░▌      ▐░▌
 ▀▀▀▀█░█▀▀▀▀ ▐░█▀▀▀▀▀▀▀█░▌▐░▌░▌     ▐░▌
     ▐░▌     ▐░▌       ▐░▌▐░▌▐░▌    ▐░▌
     ▐░▌     ▐░▌       ▐░▌▐░▌ ▐░▌   ▐░▌
     ▐░▌     ▐░▌       ▐░▌▐░▌  ▐░▌  ▐░▌
     ▐░▌     ▐░▌       ▐░▌▐░▌   ▐░▌ ▐░▌
     ▐░▌     ▐░▌       ▐░▌▐░▌    ▐░▐░▌
 ▄▄▄▄█░█▄▄▄▄ ▐░█▄▄▄▄▄▄▄█░▌▐░▌     ▐░░▌
▐░░░░░░░░░░░▌▐░░░░░░░░░░▌ ▐░▌      ▐░▌
 ▀▀▀▀▀▀▀▀▀▀▀  ▀▀▀▀▀▀▀▀▀▀   ▀        ▀
   DYNAMIC ROUTING (OSPF/ECMP), FAULT TOLERANCE & FCT (OPENFLOW 1.3)
```

[![Status](https://img.shields.io/badge/Status-Conclu%C3%ADdo%20(8%2F8%20Cen%C3%A1rios)-brightgreen)](#principais-resultados)
[![Tests](https://img.shields.io/badge/Unit%20Tests-41%20Passing-brightgreen)](tests/executando_os_testes.md)
[![Arch Linux](https://img.shields.io/badge/OS-Arch%20Linux%20%7C%20Omarchy-1793D1?logo=arch-linux&logoColor=white)](https://archlinux.org)
[![Python](https://img.shields.io/badge/Python-3.9%20(Ryu)%20%7C%203.15%20(Mininet)-3776AB?logo=python&logoColor=white)](https://python.org)
[![Mininet](https://img.shields.io/badge/Mininet-2.3.1-orange)](http://mininet.org)
[![Ryu](https://img.shields.io/badge/Ryu-4.34-blue)](https://ryu-sdn.org)
[![OpenFlow](https://img.shields.io/badge/OpenFlow-1.3-green)](https://opennetworking.org)
[![Typst](https://img.shields.io/badge/Report-Typst%20PDF-239DAD?logo=typst&logoColor=white)](relatorio/relatorio.pdf)

> **Trabalho 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho em SDN**  
> **Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra**  
> **Autores:** Alan Saar e Leonardo Herkenhoff

---

## Visão Geral

Continuação direta do Trabalho 01, evoluindo a descoberta dinâmica via LLDP/ARP para um ambiente experimental completo de **roteamento dinâmico multicaminho, tolerância a falhas em tempo real e análise científica de desempenho** em **OpenFlow 1.3**:

1. **Controlador Ryu + Grafo Direcionado NetworkX (`topo_discover.py`):**
   - Mantém `nx.DiGraph()` em tempo real (nós = DPIDs; arestas direcionadas = portas físicas `port`/`dst_port`).
   - Implementa **OSPF** (`nx.shortest_path`) e **ECMP** (`nx.all_shortest_paths` + `get_route_ecmp` com hash determinístico `CRC32` + `sorted`).
   - Resolve ARP em topologias cíclicas sem STP nem *broadcast storms* (**ARP Proxy** + flood restrito a portas de borda).
   - Instala regras IPv4 em **ordem reversa** via `install_path()` / `add_flow()` com match `(ipv4_src, ipv4_dst)`.
   - Reage instantaneamente a quedas físicas via `EventOFPPortStatus` + limpeza cirúrgica `OFPFC_DELETE` em todos os switches da rota afetada (incluindo switches a montante), preservando fluxos saudáveis, Table-Miss e ARP.
2. **Automação Experimental Mininet (`fctmain.py` e `run_experiments.sh`):**
   - CLI única (`--topology`, `--routing`, `--exp`) cobrindo **Torus 3×3** e **Spine-Leaf**, `TCLink` (`5 Mbps` núcleo / `20 Mbps` acesso), desativação de IPv6, `net.pingAll()`, monitoramento passivo com `bwm-ng` (`-a 2`, 500 ms), estresse *all-to-all* de `5 MB` via `iperf` e injeção de falha em $t = 12\text{ s}$ no Experimento 2.
3. **Análise Gráfica e Relatório Técnico (`plot_results.py`, `export_topology_graph.py`, `relatorio/relatorio.pdf`):**
   - 9 gráficos científicos em 300 DPI (8 curvas de Vazão × Tempo com todos os switches simultaneamente + 1 gráfico de barras de FCT do Exp. 1) e 2 diagramas de topologia consolidados no relatório PDF em Typst (`IFES-DOC`, 16 páginas).

---

## Principais Resultados

Todas as **8 rodadas oficiais** (blocos de 5 MB *all-to-all*, `5 Mbps` núcleo / `20 Mbps` acesso) concluíram **100% dos fluxos sem falhas**:

| Cenário | Fluxos | FCT Total (s) | FCT Médio (s) | Observação |
| :--- | :---: | :---: | :---: | :--- |
| `torus_ospf_exp1` | 72 / 72 | 57,803 | 26,156 | Referência Torus 3×3 |
| `torus_ecmp_exp1` | 72 / 72 | **50,889** | **23,604** | **-12,0%** no FCT com ECMP |
| `spineleaf_ospf_exp1` | 30 / 30 | 70,285 | 41,000 | Gargalo em `s1` (`s2` = 0,0 Mbps) |
| `spineleaf_ecmp_exp1` | 30 / 30 | **45,006** | **24,348** | **-36,0%** no FCT (`s1`/`s2` 50/50) |
| `torus_ospf_exp2` | 72 / 72 | 60,948 | 25,437 | Queda `s4↔s5` em `12,03s` → desvio `s6` |
| `torus_ecmp_exp2` | 72 / 72 | 44,981 | 24,948 | Queda `s4↔s5` em `12,03s` → desvio `s6` |
| `spineleaf_ospf_exp2` | 30 / 30 | 56,867 | 31,617 | Queda `s3↔s1` em `12,03s` ativa `s2` livre |
| `spineleaf_ecmp_exp2` | 30 / 30 | 63,065 | 27,356 | Queda `s3↔s1` em `12,02s` → migração p/ `s2` |

---

## Estrutura do Repositório

```text
.
├── topo_discover.py              # Controlador Ryu OF 1.3 (nx.DiGraph, OSPF/ECMP, install_path, PortStatus + OFPFC_DELETE)
├── fctmain.py                    # Script Mininet único (--topology, --routing, --exp, TCLink, bwm-ng, iperf)
├── run_experiments.sh            # Orquestrador das 8 execuções oficiais (suporte a --smoke)
├── plot_results.py               # Gerador dos 9 gráficos científicos (Vazão x Tempo e barras FCT, 300 DPI)
├── export_topology_graph.py      # Renderizador NetworkX das topologias Torus 3x3 e Spine-Leaf (300 DPI)
├── gerar_relatorio.sh            # Compilador do relatório técnico em Typst -> relatorio/relatorio.pdf
├── empacotar_entrega.sh          # Validação e geração do arquivo ZIP de entrega (trab-sdn-02-alan-leonardo.zip)
├── tests/
│   ├── test_routing.py           # 18 testes unitários (grafo direcionado, OSPF, ECMP, Torus 3x3, Spine-Leaf)
│   ├── test_forwarding.py        # 9 testes unitários (install_path ordem reversa, ARP Proxy, flood de borda)
│   ├── test_failover.py          # 5 testes unitários (EventOFPPortStatus, OFPFC_DELETE a montante, down_ports)
│   ├── test_fctmain.py           # 9 testes unitários (CLI, topologias, bwm-ng, simulação Exp. 1 e Exp. 2)
│   ├── test_mininet_connectivity.py # Teste real de integração Mininet + Ryu (pingAll + --test-failover)
│   └── executando_os_testes.md   # Guia completo de execução de todos os testes
├── resultados/                   # Coleta oficial das 8 rodadas (bwm_*.csv, summary_*.json, ryu_*.log)
├── relatorio/
│   ├── modelo/IFES-DOC/          # Template institucional IFES em Typst
│   ├── img/                      # 11 imagens em 300 DPI (2 topologias + 8 Vazão x Tempo + 1 barras FCT)
│   ├── relatorio.typ             # Código-fonte Typst do relatório técnico
│   └── relatorio.pdf             # Relatório técnico final compilado (16 páginas)
├── .gitignore
└── README.md
```

---

## Configuração do Ambiente (Arch Linux)

```bash
# 1. Dependências do sistema
sudo pacman -S iperf bwm-ng openvswitch typst
sudo systemctl start ovsdb-server ovs-vswitchd

# 2. Ambiente virtual Python 3.9 do Ryu + NetworkX (via uv)
uv venv --python 3.9 .venv-ryu
uv pip install --python .venv-ryu/bin/python "setuptools<58" wheel
uv pip install --python .venv-ryu/bin/python --no-build-isolation \
    "eventlet==0.30.2" "dnspython<2.0.0" "ryu==4.34" networkx
```

---

## Como Executar

### 1. Testes Automatizados (41 testes unitários + Mininet)
```bash
# Todos os 41 testes unitários (~0,4s, sem sudo)
.venv-ryu/bin/python -m unittest discover -s tests -v

# Teste real de conectividade + tolerância a falhas no Mininet
sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ecmp --test-failover
sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ospf --test-failover
```
Consulte o guia detalhado em [tests/executando_os_testes.md](tests/executando_os_testes.md).

### 2. Experimentos Individuais ou Bateria Completa das 8 Rodadas
```bash
# Execução individual (exemplos do enunciado)
sudo python3 fctmain.py --topology torus --routing ecmp --exp 1
sudo python3 fctmain.py --topology spineleaf --routing ospf --exp 2

# Smoke test rápido das 8 rodadas (1 MB, falha em 3s -> /tmp/smoke_sdn)
./run_experiments.sh --smoke

# Bateria oficial completa das 8 rodadas (5 MB, falha em 12s -> resultados/)
./run_experiments.sh
```

### 3. Gerar Gráficos, Compilar o Relatório PDF e Empacotar Entrega
```bash
# Gera diagramas + 9 gráficos em relatorio/img/
uv run --with networkx --with matplotlib python3 export_topology_graph.py --all
uv run --with matplotlib python3 plot_results.py

# Compila relatorio/relatorio.pdf (ou --watch para live-reload)
./gerar_relatorio.sh

# Valida todos os entregáveis e cria trab-sdn-02-alan-leonardo.zip
./empacotar_entrega.sh
```

---

## Licença

Projeto desenvolvido para fins educacionais e de pesquisa no Programa de Pós-Graduação em Informática (PPCOMP - IFES). Licenciado sob a licença MIT.
