#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Módulo: fctmain.py
Descrição:
    Script Mininet único e automatizado para execução dos Experimentos 1 e 2
    sobre as duas topologias fixas do Trabalho 02 (Torus 3x3 e Spine-Leaf),
    operando sob os algoritmos de roteamento OSPF e ECMP no controlador Ryu.

    Exemplos de uso (conforme especificação):
        sudo python3 fctmain.py --topology torus --routing ecmp --exp 1
        sudo python3 fctmain.py --topology spineleaf --routing ospf --exp 2

    Rotina executada em 6 etapas:
      1. Inicialização: instancia a topologia escolhida (OpenFlow 1.3 + TCLink)
         e desabilita tráfego IPv6 em todos os hosts e switches.
      2. Descoberta: aguarda a convergência LLDP no controlador Ryu e executa
         `net.pingAll()` para aprendizado de hosts e rotas iniciais.
      3. Monitoramento: inicia `bwm-ng` em background salvando a vazão de todas
         as interfaces dos switches em CSV (`resultados/bwm_<cenário>.csv`).
      4. Estresse (Iperf): inicia servidores `iperf -s` em todos os hosts e
         dispara transferências TCP "todos-para-todos" com blocos fixos (padrão 5MB).
      5. Execução do Experimento (--exp):
         - --exp 1 (FCT Clássico): aguarda a conclusão natural de todos os fluxos
           sem injeção de falhas, medindo o Flow Completion Time (FCT) total.
         - --exp 2 (Reação a Falhas): no meio do teste de estresse (pico de vazão),
           derruba o enlace especificado via `net.configLinkStatus(..., 'down')`
           (s4 <-> s5 no Torus 3x3; s3 <-> s1 no Spine-Leaf) para capturar queda
           e recuperação de vazão.
      6. Finalização: aguarda término dos fluxos, encerra processos residuais
         (`iperf`, `bwm-ng`), para o Mininet e salva o resumo estruturado em JSON.

Conceito Pedagógico (Dimensionamento Científico das Bandas com TCLink):
    Em enlaces virtuais sem limitação de banda (`Link` padrão), interfaces `veth`
    trafegam a dezenas de Gbps em RAM e 5 MB terminam em milissegundos, tornando
    invisíveis tanto os gargalos OSPF vs. ECMP quanto a queda/recuperação no Exp. 2.
    Por isso utilizamos `TCLink` com:
      - Enlaces inter-switch (núcleo): 5 Mbps (padrão, configurável via `--bw`)
      - Enlaces de acesso (host <-> switch): 20 Mbps (4x o núcleo, via `--host-bw`)
    Manter o enlace do host com 4x a banda do núcleo garante que o gargalo medido
    seja o TECIDO DE SWITCHES (OSPF concentrado vs. ECMP balanceado), e não a
    interface de rede do host. Com blocos de 5 MB (40 Mbits), cada rodada dura
    ~22s a ~42s, permitindo capturar curvas ricas no `bwm-ng` e injetar a falha
    do Experimento 2 exatamente no pico de vazão agregada (~12s).
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time

# Compatibilidade Arch Linux / mise: garante acesso ao pacote mininet sob sudo
for _p in [
    "/usr/lib/python3.15/site-packages",
    os.path.expanduser("~/.local/share/mise/installs/python/3.15.0/lib/python3.15/site-packages"),
    "/home/saar/.local/share/mise/installs/python/3.15.0/lib/python3.15/site-packages",
]:
    if os.path.exists(_p) and _p not in sys.path:
        sys.path.append(_p)

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
RYU_BIN = os.path.join(PROJECT_ROOT, ".venv-ryu", "bin", "ryu-manager")
CONTROLLER_FILE = os.path.join(PROJECT_ROOT, "topo_discover.py")
IPERF_PORT = 5001


def parse_args(argv=None):
    """
    Faz o parsing dos parâmetros de linha de comando do script experimental.

    Parâmetros obrigatórios (especificação do enunciado):
      --topology {torus,spineleaf}
      --routing  {ospf,ecmp}
      --exp      {1,2}
    """
    parser = argparse.ArgumentParser(
        description="Automação de Experimentos SDN (FCT e Tolerância a Falhas) com Mininet + Ryu."
    )
    parser.add_argument(
        "--topology",
        required=True,
        choices=["torus", "spineleaf"],
        help="Topologia fixa do experimento: 'torus' (Malha 2D 3x3) ou 'spineleaf' (2 Spines x 6 Leafs).",
    )
    parser.add_argument(
        "--routing",
        required=True,
        choices=["ospf", "ecmp"],
        help="Algoritmo de roteamento no controlador Ryu: 'ospf' ou 'ecmp'.",
    )
    parser.add_argument(
        "--exp",
        required=True,
        type=int,
        choices=[1, 2],
        help="Experimento a executar: 1 (FCT Clássico) ou 2 (Reação a Falhas).",
    )
    parser.add_argument(
        "--size",
        default="5M",
        help="Tamanho do bloco de dados por fluxo no Iperf (padrão: 5M).",
    )
    parser.add_argument(
        "--bw",
        type=float,
        default=5.0,
        help="Largura de banda em Mbps dos enlaces inter-switch via TCLink (padrão: 5.0).",
    )
    parser.add_argument(
        "--host-bw",
        type=float,
        default=20.0,
        help="Largura de banda em Mbps dos enlaces host-switch via TCLink (padrão: 20.0).",
    )
    parser.add_argument(
        "--fail-time",
        type=float,
        default=12.0,
        help="Instante (em segundos após início do Iperf) para derrubar o enlace no Exp. 2 (padrão: 12.0).",
    )
    parser.add_argument(
        "--bwm-interval",
        type=int,
        default=500,
        help="Intervalo de amostragem do bwm-ng em milissegundos (padrão: 500).",
    )
    parser.add_argument(
        "--max-wait",
        type=float,
        default=240.0,
        help="Tempo máximo de espera (segundos) pela conclusão de todos os fluxos Iperf (padrão: 240).",
    )
    parser.add_argument(
        "--output-dir",
        default=os.path.join(PROJECT_ROOT, "resultados"),
        help="Diretório onde serão gravados CSV do bwm-ng, JSON de resumo e log do Ryu.",
    )
    parser.add_argument(
        "--external-controller",
        action="store_true",
        help="Conecta a um controlador Ryu já em execução na porta 6633 sem iniciar outro processo.",
    )
    return parser.parse_args(argv)


def get_topology_spec(topology_name):
    """
    Retorna a definição estrutural completa (switches, enlaces físicos inter-switch,
    switches com hosts acoplados, métricas LLDP esperadas e enlace de falha do Exp. 2)
    para cada uma das duas topologias fixas do Trabalho 02.

    Conceito Pedagógico:
        Separar a especificação pura em grafos/listas da chamada à API do Mininet
        torna a topologia 100% auditável e testável em testes unitários sem precisar
        subir interfaces de kernel.
    """
    if topology_name == "torus":
        # Malha 2D (Torus 3x3): 9 switches com bordas horizontais e verticais em anel
        #   s1 --- s2 --- s3 (- s1)
        #    |      |      |
        #   s4 --- s5 --- s6 (- s4)
        #    |      |      |
        #   s7 --- s8 --- s9 (- s7)
        grid = [
            [1, 2, 3],
            [4, 5, 6],
            [7, 8, 9],
        ]
        switches = [f"s{i}" for i in range(1, 10)]
        inter_switch_links = []
        for r in range(3):
            for c in range(3):
                u = grid[r][c]
                right = grid[r][(c + 1) % 3]
                down = grid[(r + 1) % 3][c]
                inter_switch_links.append((f"s{u}", f"s{right}"))
                inter_switch_links.append((f"s{u}", f"s{down}"))

        hosts = [
            (f"h{i}", f"s{i}", f"10.0.0.{i}/24", f"00:00:00:00:00:{i:02x}")
            for i in range(1, 10)
        ]
        return {
            "name": "torus",
            "switches": switches,
            "inter_switch_links": inter_switch_links,
            "hosts": hosts,
            "expected_nodes": 9,
            "expected_directed_edges": 36,
            "fail_link": ("s4", "s5"),
        }

    if topology_name == "spineleaf":
        # Spine-Leaf: 2 Spines (s1, s2) e 6 Leafs (s3..s8); grafo bipartido completo
        switches = [f"s{i}" for i in range(1, 9)]
        inter_switch_links = [
            (f"s{leaf}", f"s{spine}")
            for leaf in range(3, 9)
            for spine in (1, 2)
        ]
        # Hosts conectados apenas aos switches de borda (Leafs s3..s8)
        hosts = [
            (f"h{leaf}", f"s{leaf}", f"10.0.0.{leaf}/24", f"00:00:00:00:00:{leaf:02x}")
            for leaf in range(3, 9)
        ]
        return {
            "name": "spineleaf",
            "switches": switches,
            "inter_switch_links": inter_switch_links,
            "hosts": hosts,
            "expected_nodes": 8,
            "expected_directed_edges": 24,
            "fail_link": ("s3", "s1"),
        }

    raise ValueError(f"Topologia desconhecida: '{topology_name}'. Use 'torus' ou 'spineleaf'.")


def build_bwm_ng_command(output_csv, interval_ms=500):
    """
    Monta o comando do monitor passivo `bwm-ng` em formato CSV.

    Conceito Pedagógico (Monitoramento Passivo via /proc/net/dev):
        O `bwm-ng` lê diretamente os contadores do kernel Linux (`/proc/net/dev`)
        para todas as interfaces virtuais dos switches (`s1-eth1`, `s2-eth1`, ...),
        sem injetar nenhum pacote adicional na rede de dados.
        A flag `-a 2` garante que mesmo interfaces derrubadas no Experimento 2
        continuem sendo registradas com vazão zero, preservando a continuidade
        da série temporal no CSV para plotagem dos gráficos.
    """
    return [
        "bwm-ng",
        "-o", "csv",
        "-u", "bits",
        "-T", "rate",
        "-t", str(interval_ms),
        "-C", ",",
        "-a", "2",
        "-F", output_csv,
    ]


def summarize_flow_results(per_flow_records, total_fct_s):
    """
    Consolida estatísticas dos fluxos Iperf (concluídos, falhos, média/máximo de FCT).
    """
    completed = [r for r in per_flow_records if r["exit_code"] == 0]
    failed = [r for r in per_flow_records if r["exit_code"] != 0]
    durations = [r["fct_s"] for r in completed]
    return {
        "total_flows": len(per_flow_records),
        "completed_flows": len(completed),
        "failed_flows": len(failed),
        "fct_seconds": round(total_fct_s, 4),
        "avg_flow_fct_seconds": round(sum(durations) / len(durations), 4) if durations else None,
        "max_flow_fct_seconds": round(max(durations), 4) if durations else None,
        "min_flow_fct_seconds": round(min(durations), 4) if durations else None,
    }


def is_tcp_port_open(host, port, timeout=0.5):
    """Retorna True se já existe um serviço TCP aceitando conexões em host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_tcp_port(host, port, timeout=15.0, proc=None):
    """Aguarda até o controlador Ryu abrir a porta TCP 6633."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if is_tcp_port_open(host, port, timeout=0.4):
            return True
        time.sleep(0.2)
    return False


def wait_for_lldp_convergence(log_path, expected_nodes, expected_edges, timeout=20.0):
    """
    Aguarda o controlador Ryu registrar no log que o grafo NetworkX atingiu
    exatamente o número esperado de switches e arestas direcionadas via LLDP.
    """
    target_snippet = f"{expected_nodes} nós, {expected_edges} arestas direcionadas"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log_path and os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                if target_snippet in f.read():
                    return True
        time.sleep(0.3)
    return False


def disable_ipv6(net):
    """
    Desabilita a pilha IPv6 em todos os hosts e switches (Passo 1 do enunciado).

    Conceito Pedagógico:
        Por padrão, interfaces Linux recém-criadas emitem pacotes IPv6 de descoberta
        de vizinhos (ICMPv6 NDP / Router Solicitation / mDNS). Desabilitar o IPv6
        elimina ruído no plano de controle (Packet-In indesejados) e garante que o
        `bwm-ng` registre exclusivamente o tráfego experimental IPv4.
    """
    for node in list(net.hosts) + list(net.switches):
        node.cmd("sysctl -w net.ipv6.conf.all.disable_ipv6=1 >/dev/null 2>&1")
        node.cmd("sysctl -w net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1")
        node.cmd("sysctl -w net.ipv6.conf.lo.disable_ipv6=1 >/dev/null 2>&1")


def build_mininet_network(spec, bw_mbps, host_bw_mbps):
    """
    Instancia a rede Mininet a partir de `spec` utilizando OpenFlow 1.3 e TCLink.
    """
    from mininet.net import Mininet
    from mininet.node import RemoteController, OVSKernelSwitch
    from mininet.link import TCLink

    net = Mininet(
        controller=RemoteController,
        switch=OVSKernelSwitch,
        link=TCLink,
        autoSetMacs=False,
    )
    net.addController("c0", controller=RemoteController, ip="127.0.0.1", port=6633)

    sw_objs = {}
    for sw_name in spec["switches"]:
        sw_objs[sw_name] = net.addSwitch(sw_name, protocols="OpenFlow13")

    # Enlaces inter-switch com limitação de banda `bw_mbps` (ex.: 5 Mbps)
    for sw_u, sw_v in spec["inter_switch_links"]:
        net.addLink(sw_objs[sw_u], sw_objs[sw_v], bw=bw_mbps)

    # Enlaces de acesso host <-> switch com banda `host_bw_mbps` (ex.: 20 Mbps)
    for h_name, sw_name, ip_cidr, mac_addr in spec["hosts"]:
        host = net.addHost(h_name, ip=ip_cidr, mac=mac_addr)
        net.addLink(host, sw_objs[sw_name], bw=host_bw_mbps)

    return net


def collect_switch_interfaces(net):
    """
    Mapeia cada switch para sua lista de interfaces físicas virtuais (`sX-ethY`),
    ignorando a interface de loopback `lo`. Útil para agregação por switch nos gráficos.
    """
    mapping = {}
    for sw in net.switches:
        mapping[sw.name] = [
            intf.name for intf in sw.intfList()
            if intf.name != "lo"
        ]
    return mapping


def start_iperf_servers(hosts):
    """
    Inicia um servidor `iperf -s` em cada host (suporta múltiplas conexões
    simultâneas via pthreads no iperf 2). Retorna lista de processos abertos.
    """
    server_procs = []
    for h in hosts:
        proc = h.popen(
            ["iperf", "-s", "-p", str(IPERF_PORT)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        server_procs.append(proc)
    return server_procs


def run_all_to_all_iperf(net, args, spec):
    """
    Executa a carga de estresse "todos-para-todos" com blocos fixos de `args.size`
    via `iperf` e, caso `args.exp == 2`, injeta a falha de enlace no instante
    `args.fail_time` durante o pico de vazão.

    Retorna dicionário com timestamps exatos, metadados da falha e lista de FCTs.
    """
    hosts = list(net.hosts)
    total_pairs = len(hosts) * (len(hosts) - 1)
    print(
        f"[4/6] Iniciando estresse Iperf 'todos-para-todos': "
        f"{len(hosts)} hosts -> {total_pairs} fluxos simultâneos de {args.size}..."
    )

    # Dispara todos os pares (h_src -> h_dst) simultaneamente
    client_entries = []
    start_unix_ts = time.time()
    start_mono = time.monotonic()

    for src in hosts:
        for dst in hosts:
            if src is dst:
                continue
            proc = src.popen(
                ["iperf", "-c", dst.IP(), "-p", str(IPERF_PORT), "-n", args.size],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            client_entries.append({
                "src": src.name,
                "dst": dst.name,
                "proc": proc,
                "done": False,
                "fct_s": None,
                "exit_code": None,
            })

    # Loop de monitoramento dos fluxos + injeção condicional de falha no Exp. 2
    fail_injected = False
    fail_unix_ts = None
    fail_elapsed_s = None
    sw_a, sw_b = spec["fail_link"]

    if args.exp == 1:
        print("[5/6] Experimento 1 (FCT Clássico): aguardando conclusão natural de todos os fluxos...")
    else:
        print(
            f"[5/6] Experimento 2 (Reação a Falhas): falha programada no enlace "
            f"{sw_a} <-> {sw_b} em t = {args.fail_time:.1f}s..."
        )

    last_progress_print = 0.0
    timed_out = False

    while True:
        now_mono = time.monotonic()
        elapsed = now_mono - start_mono

        # Verifica término individual de cada cliente Iperf
        completed_count = 0
        for entry in client_entries:
            if not entry["done"]:
                ret = entry["proc"].poll()
                if ret is not None:
                    entry["done"] = True
                    entry["fct_s"] = round(elapsed, 4)
                    entry["exit_code"] = ret
            if entry["done"]:
                completed_count += 1

        # Injeção de falha no Experimento 2 no instante programado
        if args.exp == 2 and not fail_injected and elapsed >= args.fail_time:
            fail_unix_ts = time.time()
            fail_elapsed_s = round(elapsed, 4)
            print(
                f"      >>> [FALHA INJETADA em t = {fail_elapsed_s:.2f}s | "
                f"unix = {fail_unix_ts:.3f}] net.configLinkStatus('{sw_a}', '{sw_b}', 'down') "
                f"({completed_count}/{total_pairs} fluxos já concluídos)"
            )
            net.configLinkStatus(sw_a, sw_b, "down")
            fail_injected = True

        # Progresso periódico a cada 5 segundos
        if elapsed - last_progress_print >= 5.0:
            print(f"      [t = {elapsed:5.1f}s] Fluxos concluídos: {completed_count}/{total_pairs}")
            last_progress_print = elapsed

        if completed_count == total_pairs:
            break

        if elapsed >= args.max_wait:
            timed_out = True
            print(f"      [AVISO] Tempo limite ({args.max_wait}s) atingido com {completed_count}/{total_pairs} fluxos concluídos.")
            for entry in client_entries:
                if not entry["done"]:
                    entry["proc"].terminate()
                    entry["done"] = True
                    entry["fct_s"] = round(elapsed, 4)
                    entry["exit_code"] = -1
            break

        time.sleep(0.1)

    end_unix_ts = time.time()
    total_fct_s = time.monotonic() - start_mono

    # Garante fechamento limpo de todos os handles de processo
    for entry in client_entries:
        try:
            entry["proc"].wait(timeout=1)
        except subprocess.TimeoutExpired:
            entry["proc"].kill()

    per_flow = [
        {
            "src": e["src"],
            "dst": e["dst"],
            "fct_s": e["fct_s"],
            "exit_code": e["exit_code"],
        }
        for e in client_entries
    ]
    stats = summarize_flow_results(per_flow, total_fct_s)

    return {
        "start_unix_ts": start_unix_ts,
        "end_unix_ts": end_unix_ts,
        "timed_out": timed_out,
        "fail_injected": fail_injected,
        "fail_link": [sw_a, sw_b] if args.exp == 2 else None,
        "fail_unix_ts": fail_unix_ts,
        "fail_elapsed_s": fail_elapsed_s,
        "stats": stats,
        "per_flow_fct": per_flow,
    }


def main(argv=None):
    args = parse_args(argv)

    if os.geteuid() != 0:
        print("[Erro] fctmain.py precisa ser executado com sudo (Mininet/OVS/TCLink).")
        print(
            f"       Ex.: sudo python3 fctmain.py --topology {args.topology} "
            f"--routing {args.routing} --exp {args.exp}"
        )
        sys.exit(2)

    os.makedirs(args.output_dir, exist_ok=True)
    scenario_tag = f"{args.topology}_{args.routing}_exp{args.exp}"
    bwm_csv_path = os.path.join(args.output_dir, f"bwm_{scenario_tag}.csv")
    summary_json_path = os.path.join(args.output_dir, f"summary_{scenario_tag}.json")
    ryu_log_path = os.path.join(args.output_dir, f"ryu_{scenario_tag}.log")

    spec = get_topology_spec(args.topology)

    from mininet.clean import cleanup
    from mininet.log import setLogLevel

    setLogLevel("warning")
    cleanup()

    print("=" * 74)
    print(
        f"  EXPERIMENTO SDN 02 | Cenário: {scenario_tag.upper()} "
        f"| Bloco: {args.size} | Link: {args.bw} Mbps (Host: {args.host_bw} Mbps)"
    )
    print("=" * 74)

    # Decide se inicia o Ryu automaticamente ou usa um controlador já em execução
    ryu_proc = None
    ryu_log_file = None
    using_external = args.external_controller or is_tcp_port_open("127.0.0.1", 6633)

    if using_external:
        print("[1/6] Controlador externo detectado em 127.0.0.1:6633 (conectando diretamente).")
    else:
        if not os.path.exists(RYU_BIN):
            print(f"[Erro] Ambiente .venv-ryu não encontrado em {RYU_BIN}.")
            sys.exit(2)
        print(f"[1/6] Iniciando controlador Ryu (ROUTING_METHOD={args.routing})...")
        ryu_env = os.environ.copy()
        ryu_env["ROUTING_METHOD"] = args.routing
        ryu_log_file = open(ryu_log_path, "w", encoding="utf-8")
        ryu_proc = subprocess.Popen(
            [RYU_BIN, "--observe-links", CONTROLLER_FILE],
            cwd=PROJECT_ROOT,
            env=ryu_env,
            stdout=ryu_log_file,
            stderr=subprocess.STDOUT,
        )
        if not wait_for_tcp_port("127.0.0.1", 6633, timeout=15.0, proc=ryu_proc):
            print(f"[Erro] Controlador Ryu não abriu a porta 6633. Veja {ryu_log_path}.")
            ryu_proc.terminate()
            ryu_log_file.close()
            sys.exit(1)

    net = None
    bwm_proc = None
    server_procs = []

    try:
        # Etapa 1: Instanciar topologia e desabilitar IPv6
        print(
            f"[1/6] Instanciando topologia '{args.topology}' "
            f"({len(spec['switches'])} switches, {len(spec['hosts'])} hosts) e desabilitando IPv6..."
        )
        net = build_mininet_network(spec, bw_mbps=args.bw, host_bw_mbps=args.host_bw)
        net.start()
        disable_ipv6(net)

        # Etapa 2: Aguardar LLDP e executar pingAll() para o controlador aprender todas as rotas
        print(
            f"[2/6] Aguardando descoberta LLDP "
            f"({spec['expected_nodes']} nós, {spec['expected_directed_edges']} arestas direcionadas)..."
        )
        if ryu_proc is not None:
            ok_lldp = wait_for_lldp_convergence(
                ryu_log_path,
                expected_nodes=spec["expected_nodes"],
                expected_edges=spec["expected_directed_edges"],
                timeout=20.0,
            )
            if ok_lldp:
                print("      [OK] Topologia 100% descoberta no grafo direcionado NetworkX!")
            else:
                print("      [Aviso] Timeout aguardando convergência total no log; prosseguindo...")
        else:
            time.sleep(5.0)

        print("[2/6] Executando net.pingAll() para aprendizado de hosts e rotas iniciais...")
        ping_loss = net.pingAll(timeout="1")
        print(f"      Perda no pingAll inicial: {ping_loss:.1f}%")
        if ping_loss > 0.0:
            print("      [AVISO] Houve perda no pingAll inicial; verifique o log do controlador!")

        switch_interfaces = collect_switch_interfaces(net)

        # Etapa 3: Iniciar captura passiva de vazão com bwm-ng em background
        if os.path.exists(bwm_csv_path):
            os.remove(bwm_csv_path)
        bwm_cmd = build_bwm_ng_command(bwm_csv_path, interval_ms=args.bwm_interval)
        print(f"[3/6] Iniciando bwm-ng em background -> {bwm_csv_path}")
        bwm_proc = subprocess.Popen(
            bwm_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Pequena margem inicial no CSV (linha de base em 0 Mbps antes do estresse)
        time.sleep(2.0)

        # Etapa 4 & 5: Servidores Iperf + clientes all-to-all (+ falha no Exp. 2)
        server_procs = start_iperf_servers(net.hosts)
        time.sleep(1.0)
        exp_result = run_all_to_all_iperf(net, args, spec)

        # Margem final no CSV (curva retorna a 0 Mbps após término dos fluxos)
        time.sleep(2.0)

        # Consolida e grava resumo JSON do experimento
        summary = {
            "scenario": scenario_tag,
            "topology": args.topology,
            "routing": args.routing,
            "exp": args.exp,
            "transfer_size": args.size,
            "inter_switch_bw_mbps": args.bw,
            "host_access_bw_mbps": args.host_bw,
            "bwm_interval_ms": args.bwm_interval,
            "ping_loss_pct": ping_loss,
            "bwm_csv": bwm_csv_path,
            "ryu_log": ryu_log_path if ryu_proc is not None else None,
            "switch_interfaces": switch_interfaces,
            "start_unix_ts": exp_result["start_unix_ts"],
            "end_unix_ts": exp_result["end_unix_ts"],
            "timed_out": exp_result["timed_out"],
            "fail_injected": exp_result["fail_injected"],
            "fail_link": exp_result["fail_link"],
            "fail_unix_ts": exp_result["fail_unix_ts"],
            "fail_elapsed_s": exp_result["fail_elapsed_s"],
            "stats": exp_result["stats"],
            "per_flow_fct": exp_result["per_flow_fct"],
        }
        with open(summary_json_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)

        stats = exp_result["stats"]
        print("\n" + "=" * 74)
        print(f"  RESULTADO CONSOLIDADO — {scenario_tag.upper()}")
        print("=" * 74)
        print(f"  Fluxos concluídos:     {stats['completed_flows']}/{stats['total_flows']} (falhos: {stats['failed_flows']})")
        print(f"  FCT Total (parede):    {stats['fct_seconds']:.3f} s")
        print(f"  FCT Médio por fluxo:   {stats['avg_flow_fct_seconds']} s")
        if exp_result["fail_injected"]:
            print(f"  Falha injetada:        {exp_result['fail_link'][0]} <-> {exp_result['fail_link'][1]} em t = {exp_result['fail_elapsed_s']:.2f}s")
        print(f"  CSV bwm-ng:            {bwm_csv_path}")
        print(f"  Resumo JSON:           {summary_json_path}")
        print("=" * 74)

    finally:
        # Etapa 6: Finalização limpa de todos os processos residuais
        print("[6/6] Finalizando processos residuais (bwm-ng, iperf, Mininet, Ryu)...")
        if bwm_proc is not None:
            bwm_proc.terminate()
            try:
                bwm_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                bwm_proc.kill()

        for sp in server_procs:
            sp.terminate()
            try:
                sp.wait(timeout=2)
            except subprocess.TimeoutExpired:
                sp.kill()

        # Garante encerramento de eventuais processos iperf órfãos nos namespaces dos hosts
        if net is not None:
            for h in net.hosts:
                h.cmd("pkill -9 iperf >/dev/null 2>&1 || true")
            net.stop()

        if ryu_proc is not None:
            ryu_proc.terminate()
            try:
                ryu_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                ryu_proc.kill()
        if ryu_log_file is not None:
            ryu_log_file.close()

        cleanup()
        print("[6/6] Ambiente encerrado com sucesso.")


if __name__ == "__main__":
    main()
