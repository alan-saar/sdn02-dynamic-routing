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

[![Status](https://img.shields.io/badge/Status-Em%20Desenvolvimento%20(In%C3%ADcio%20T2)-yellow)](#status-do-desenvolvimento)
[![Arch Linux](https://img.shields.io/badge/OS-Arch%20Linux%20%7C%20Omarchy-1793D1?logo=arch-linux&logoColor=white)](https://archlinux.org)
[![Python](https://img.shields.io/badge/Python-3.9%20(Ryu)%20%7C%203.15%20(Mininet)-3776AB?logo=python&logoColor=white)](https://python.org)
[![Mininet](https://img.shields.io/badge/Mininet-2.3.1-orange)](http://mininet.org)
[![Ryu](https://img.shields.io/badge/Ryu-4.34-blue)](https://ryu-sdn.org)
[![OpenFlow](https://img.shields.io/badge/OpenFlow-1.3-green)](https://opennetworking.org)
[![Typst](https://img.shields.io/badge/Report-Typst-239DAD?logo=typst&logoColor=white)](https://typst.app)

> **Trabalho 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho em SDN**  
> **Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra**  
> **Autores:** Alan Saar e Leonardo Herkenhoff

---

## Visão Geral

Continuação direta do Trabalho 01 (descoberta dinâmica de topologias via LLDP e ARP com Ryu e Mininet). Nesta segunda etapa, o projeto evolui a base de descoberta para um ambiente experimental completo de **roteamento dinâmico, tolerância a falhas em tempo real e análise científica de desempenho** sobre **OpenFlow 1.3**:

1. **Modelagem em Grafos e Roteamento (Ryu + NetworkX):** Instanciação dinâmica de um grafo direcionado em tempo de execução para cálculo de rotas **OSPF** (menor caminho) e **ECMP** (múltiplos menores caminhos com balanceamento via função de hash).
2. **Instalação Proativa e Tolerância a Falhas:** Instalação de regras de fluxo OpenFlow 1.3 (`install_path()` / `add_flow()`) e reação automática a quedas de enlace via `EventOFPPortStatus`, atualizando o grafo e removendo fluxos rompidos com `OFPFC_DELETE` para reconvergência imediata.
3. **Automação Experimental no Mininet (`fctmain.py`):** Script único parametrizado por linha de comando (`--topology`, `--routing`, `--exp`) cobrindo desativação de IPv6, descoberta inicial (`pingAll`), monitoramento passivo com **bwm-ng** e tráfego de estresse "todos para todos" com **Iperf**.
4. **Análise Acadêmica e Relatório Técnico (Typst):** Geração de gráficos em qualidade de publicação (Vazão × Tempo com todos os switches plotados simultaneamente e gráfico de barras de FCT) consolidados em relatório PDF no modelo institucional `IFES-DOC`.

---

## Escopo Experimental

Os testes serão conduzidos sobre **2 topologias fixas**, **2 algoritmos de roteamento** (`ospf` e `ecmp`) e **2 experimentos**, totalizando **8 execuções**:

### Experimentos
* **Experimento 1 — Flow Completion Time (FCT):** Tráfego de estresse *all-to-all* com blocos fixos de dados via `iperf` (ex.: 5 MB) sem injeção de falhas, medindo o tempo total de conclusão dos fluxos e a distribuição de vazão entre switches.
* **Experimento 2 — Reação a Falhas e Recuperação:** No meio do teste de estresse (pico de vazão agregada), derruba-se intencionalmente um enlace de núcleo via API do Mininet (`net.configLinkStatus(..., 'down')`), registrando a queda de vazão e a curva de convergência/recuperação da rede.

### Topologias Fixas

| Topologia | Estrutura | Enlace Derrubado no Exp. 2 |
| :--- | :--- | :--- |
| **Torus 3×3 (Malha 2D)** | 9 switches (`s1`–`s9`) em grade 3×3 com fechamento em anel horizontal e vertical | `s4` — `s5` |
| **Spine-Leaf** | 2 Spines (`s1`, `s2`) e 6 Leafs (`s3`–`s8`); cada Leaf conecta-se a ambos os Spines | `s3` — `s1` (Leaf ↔ Spine 1) |

```text
Torus 3x3 (bordas fechadas em anel)        Spine-Leaf (2 Spines x 6 Leafs)

   s1 --- s2 --- s3                            s1 (Spine)     s2 (Spine)
   |      |      |                             /  |  |  \     /  |  |  \
   s4 --- s5 --- s6                           (todos os Leafs conectados
   |      |      |                             a ambos os Spines)
   s7 --- s8 --- s9                           s3   s4   s5   s6   s7   s8
```

---

## Status do Desenvolvimento

> **Fase atual:** Inicialização do repositório do Trabalho 02 a partir da base validada do Trabalho 01.

- [x] Importação da base do Trabalho 01 (controlador de descoberta, scripts de automação, template Typst `IFES-DOC`)
- [ ] Evolução do controlador Ryu: grafo direcionado `NetworkX`, `find_route()` (OSPF e ECMP com hash) e `install_path()`
- [ ] Tolerância a falhas no Ryu: tratamento de `EventOFPPortStatus` + limpeza de fluxos (`OFPFC_DELETE`) e recálculo de rotas
- [ ] Criação do script Mininet `fctmain.py` com topologias **Torus 3×3** e **Spine-Leaf**, CLI (`--topology`, `--routing`, `--exp`), desativação de IPv6, `iperf` *all-to-all*, `bwm-ng` e injeção de falha no Exp. 2
- [ ] Execução automatizada das 8 combinações experimentais e coleta dos logs/CSVs
- [ ] Scripts de plotagem (Vazão × Tempo por cenário e gráfico de barras comparativo de FCT)
- [ ] Redação do relatório técnico em Typst (`relatorio/relatorio.typ` → `relatorio/relatorio.pdf`) e empacotamento da entrega

---

## Estrutura do Repositório

Estado atual da árvore de arquivos (base herdada do Trabalho 01 a ser adaptada para o Trabalho 02):

```text
.
├── topo_discover.py              # Base do controlador Ryu (OpenFlow 1.3, LLDP e ARP) -> evoluir para OSPF/ECMP + falhas
├── teste_topologia.py            # Base Mininet do T1 -> referência/evolução para fctmain.py
├── export_topology_graph.py      # Renderizador de grafos NetworkX (300 DPI) -> adaptar para Torus 3x3 e Spine-Leaf
├── run_experiments.sh            # Orquestrador de testes e setup do .venv-ryu -> adaptar para as 8 execuções do T2
├── gerar_relatorio.sh            # Compilador automatizado do relatório em Typst (suporte a --watch)
├── empacotar_entrega.sh          # Validação e geração do arquivo ZIP de entrega
├── relatorio/
│   ├── modelo/IFES-DOC/          # Template institucional IFES em Typst e logos
│   └── relatorio.typ             # Fonte do relatório técnico (a ser reescrito para o Trabalho 02)
├── .gitignore                    # Regras de exclusão (devrefs, venv, caches, zip)
└── README.md                     # Este documento
```

---

## Configuração do Ambiente no Arch Linux

O Mininet opera no espaço de kernel com o Python do sistema (3.15), enquanto o Ryu requer bibliotecas legadas (`eventlet==0.30.2`, `setuptools<58`), rodando em um ambiente virtual Python 3.9 isolado e comunicando-se via TCP (`127.0.0.1:6633`).

### 1. Ferramentas do Sistema Necessárias
Certifique-se de possuir instalados:
* `mininet` e `openvswitch`
* `iperf` (gerador de tráfego *all-to-all*)
* `bwm-ng` (monitor de largura de banda em background)
* `uv` (gerenciador de ambientes Python)
* `typst` (compilação do relatório técnico em PDF)

### 2. Preparar o ambiente virtual do Ryu com `uv`

```bash
# 1. Cria o ambiente virtual com Python 3.9
uv venv --python 3.9 .venv-ryu

# 2. Instala setuptools legado e wheel
uv pip install --python .venv-ryu/bin/python "setuptools<58" wheel

# 3. Instala o Ryu, dependências estáveis e NetworkX para cálculo de rotas
uv pip install --python .venv-ryu/bin/python --no-build-isolation \
    "eventlet==0.30.2" "dnspython<2.0.0" "ryu==4.34" networkx
```

Valide a instalação:
```bash
.venv-ryu/bin/ryu-manager --version
# Saída esperada: ryu-manager 4.34
```

---

## Interface de Execução Prevista (Trabalho 02)

Conforme especificação do trabalho, o script Mininet (`fctmain.py`) receberá a topologia, o algoritmo de roteamento e o experimento via linha de comando:

```bash
# Experimento 1 (FCT clássico) — Torus 3x3 com ECMP
sudo python3 fctmain.py --topology torus --routing ecmp --exp 1

# Experimento 2 (Reação a falhas) — Spine-Leaf com OSPF
sudo python3 fctmain.py --topology spineleaf --routing ospf --exp 2
```

> **Nota:** O script `fctmain.py` e as novas rotinas de roteamento/falha do controlador serão implementados nas próximas etapas do desenvolvimento.

---

## Compilação do Relatório Técnico

O relatório técnico utiliza **Typst** sobre o modelo oficial do IFES (`relatorio/modelo/IFES-DOC/`):

```bash
# Compilação única (gera relatorio/relatorio.pdf)
./gerar_relatorio.sh

# Modo contínuo (recompila automaticamente ao salvar)
./gerar_relatorio.sh --watch
```

---

## Licença

Projeto desenvolvido para fins educacionais e de pesquisa no Programa de Pós-Graduação em Informática (PPCOMP — IFES). Licenciado sob a licença MIT.
