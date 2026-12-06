#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Teste de Integração Real no Mininet + Ryu (Passos 3, 4 e 5)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Objetivo Pedagógico (Fluxo TDD: Green no Passo 3, Red -> Green no Passo 5):
    Executa o controlador real `topo_discover.py` junto com switches Open vSwitch
    (OpenFlow 1.3) no Mininet sobre as duas topologias oficiais do trabalho
    (Torus 3x3 e Spine-Leaf), validando duas fases:

      FASE 1 (Conectividade Normal — valida o Passo 3):
        - Roda `net.pingAll()` sobre topologia cíclica (sem tempestade de broadcast).
        - Exige 0% de perda de pacotes.
        - Inspeciona as Flow Tables reais dos switches (`ovs-ofctl dump-flows`)
          para comprovar na prática a diferença entre OSPF e ECMP.

      FASE 2 (--test-failover — teste RED antes do Passo 5, GREEN após o Passo 5):
        - Derruba o enlace físico especificado no Experimento 2:
            * Torus 3x3:  net.configLinkStatus('s4', 's5', 'down')
            * Spine-Leaf: net.configLinkStatus('s3', 's1', 'down')
        - Executa pings imediatamente após a queda.
        - ANTES do Passo 5 (sem EventOFPPortStatus + OFPFC_DELETE): este teste
          FALHA propositalmente, pois as regras obsoletas continuam presas nas
          Flow Tables apontando para a porta caída (efeito "buraco negro").
        - APÓS o Passo 5: o mesmo comando passa a ter 0% de perda, comprovando
          a limpeza automática de fluxos e o recálculo imediato de rotas.

Exemplos de execução:
    # 1. Validar Passo 3 (pingAll + distribuição de fluxos OSPF vs ECMP):
    sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ospf
    sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ecmp
    sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ecmp

    # 2. Reproduzir a FALHA esperada (RED) antes do Passo 5 (e validar GREEN depois):
    sudo python3 tests/test_mininet_connectivity.py --topology torus --routing ospf --test-failover
    sudo python3 tests/test_mininet_connectivity.py --topology spineleaf --routing ospf --test-failover
"""

import argparse
import os
import re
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

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RYU_BIN = os.path.join(PROJECT_ROOT, ".venv-ryu", "bin", "ryu-manager")
CONTROLLER_FILE = os.path.join(PROJECT_ROOT, "topo_discover.py")
RYU_LOG_FILE = "/tmp/ryu_mininet_test.log"


def wait_for_tcp_port(host, port, timeout=15.0, proc=None):
    """Aguarda até que o controlador Ryu esteja escutando na porta TCP 6633."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def wait_for_lldp_convergence(log_path, expected_nodes, expected_edges, timeout=15.0):
    """
    Aguarda o controlador Ryu registrar no log que o grafo direcionado NetworkX
    atingiu exatamente o número esperado de nós e arestas direcionadas via LLDP.
    """
    target_snippet = f"{expected_nodes} nós, {expected_edges} arestas direcionadas"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                if target_snippet in f.read():
                    return True
        time.sleep(0.3)
    return False


def disable_ipv6(net):
    """Desabilita IPv6 em todos os hosts e switches (requisito do enunciado)."""
    for node in list(net.hosts) + list(net.switches):
        node.cmd("sysctl -w net.ipv6.conf.all.disable_ipv6=1 >/dev/null 2>&1")
        node.cmd("sysctl -w net.ipv6.conf.default.disable_ipv6=1 >/dev/null 2>&1")


def build_mininet_topology(topology_name):
    """
    Instancia no Mininet a topologia escolhida (OpenFlow 1.3 + RemoteController):
      - torus:     9 switches (s1..s9) em Torus 3x3 + 1 host por switch (h1..h9)
      - spineleaf: 2 Spines (s1, s2) + 6 Leafs (s3..s8) + 1 host por Leaf (h3..h8)
    """
    from mininet.net import Mininet
    from mininet.node import RemoteController, OVSKernelSwitch

    net = Mininet(controller=RemoteController, switch=OVSKernelSwitch)
    net.addController("c0", controller=RemoteController, ip="127.0.0.1", port=6633)

    switches = {}

    if topology_name == "torus":
        grid = [
            [1, 2, 3],
            [4, 5, 6],
            [7, 8, 9],
        ]
        for i in range(1, 10):
            switches[i] = net.addSwitch(f"s{i}", protocols="OpenFlow13")

        # Enlaces da grade 3x3 com fechamento em anel horizontal e vertical
        for r in range(3):
            for c in range(3):
                u = grid[r][c]
                right = grid[r][(c + 1) % 3]
                down = grid[(r + 1) % 3][c]
                net.addLink(switches[u], switches[right])
                net.addLink(switches[u], switches[down])

        # Um host dedicado por switch (h1..h9 -> 10.0.0.1..10.0.0.9)
        for i in range(1, 10):
            h = net.addHost(f"h{i}", ip=f"10.0.0.{i}/24", mac=f"00:00:00:00:00:{i:02x}")
            net.addLink(h, switches[i])

        meta = {
            "expected_nodes": 9,
            "expected_edges": 36,
            "fail_link": ("s4", "s5"),
            "fail_checks": [("h4", "10.0.0.5"), ("h5", "10.0.0.4")],
        }
        return net, meta

    if topology_name == "spineleaf":
        for i in range(1, 9):
            switches[i] = net.addSwitch(f"s{i}", protocols="OpenFlow13")

        # Cada Leaf (s3..s8) conecta-se aos dois Spines (s1, s2)
        for leaf in range(3, 9):
            net.addLink(switches[leaf], switches[1])
            net.addLink(switches[leaf], switches[2])

        # Um host em cada Leaf (h3..h8 -> 10.0.0.3..10.0.0.8); Spines não têm hosts
        for leaf in range(3, 9):
            h = net.addHost(
                f"h{leaf}",
                ip=f"10.0.0.{leaf}/24",
                mac=f"00:00:00:00:00:{leaf:02x}",
            )
            net.addLink(h, switches[leaf])

        meta = {
            "expected_nodes": 8,
            "expected_edges": 24,
            "fail_link": ("s3", "s1"),
            "fail_checks": [("h3", f"10.0.0.{dst}") for dst in range(4, 9)],
        }
        return net, meta

    raise ValueError(f"Topologia inválida: {topology_name}")


def count_ipv4_flows(switch_name):
    """Conta quantas regras IPv4 (priority=20, ip) estão instaladas em um switch OVS."""
    out = subprocess.check_output(
        ["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", switch_name],
        text=True,
        stderr=subprocess.DEVNULL,
    )
    return sum(1 for line in out.splitlines() if "priority=20" in line and "ip," in line)


def dump_matching_flows(switch_name, src_ip, dst_ip):
    """Retorna as linhas da Flow Table do switch que casam com (src_ip -> dst_ip)."""
    out = subprocess.check_output(
        ["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", switch_name],
        text=True,
        stderr=subprocess.DEVNULL,
    )
    return [
        line.strip()
        for line in out.splitlines()
        if f"nw_src={src_ip}" in line and f"nw_dst={dst_ip}" in line
    ]


def ping_host(src_host, dst_ip, count=3, timeout=1):
    """Executa ping de `src_host` até `dst_ip` e retorna (sucesso: bool, perda_pct: float)."""
    output = src_host.cmd(f"ping -c {count} -W {timeout} {dst_ip}")
    match = re.search(r"(\d+(?:\.\d+)?)% packet loss", output)
    loss = float(match.group(1)) if match else 100.0
    return loss == 0.0, loss


def main():
    parser = argparse.ArgumentParser(
        description="Teste de integração Mininet + Ryu para validar Passo 3 e preparar Passo 5."
    )
    parser.add_argument(
        "--topology",
        choices=["torus", "spineleaf"],
        default="spineleaf",
        help="Topologia a testar (padrão: spineleaf)",
    )
    parser.add_argument(
        "--routing",
        choices=["ospf", "ecmp"],
        default="ospf",
        help="Algoritmo de roteamento no Ryu (padrão: ospf)",
    )
    parser.add_argument(
        "--test-failover",
        action="store_true",
        help="Executa também a Fase 2 (queda de enlace do Exp. 2 — RED antes do Passo 5)",
    )
    args = parser.parse_args()

    if os.geteuid() != 0:
        print("[Erro] Este teste precisa ser executado com sudo (Mininet/OVS).")
        print(f"       Ex.: sudo python3 tests/test_mininet_connectivity.py --topology {args.topology} --routing {args.routing}")
        sys.exit(2)

    if not os.path.exists(RYU_BIN):
        print(f"[Erro] Ambiente .venv-ryu não encontrado em {RYU_BIN}.")
        sys.exit(2)

    from mininet.clean import cleanup
    from mininet.log import setLogLevel

    setLogLevel("warning")
    cleanup()

    print("=" * 72)
    print(f"  TESTE MININET + RYU | Topologia: {args.topology.upper()} | Roteamento: {args.routing.upper()}")
    print("=" * 72)

    # 1. Inicia o controlador Ryu em background
    ryu_env = os.environ.copy()
    ryu_env["ROUTING_METHOD"] = args.routing
    ryu_log = open(RYU_LOG_FILE, "w", encoding="utf-8")
    print(f"[1/4] Iniciando Ryu (ROUTING_METHOD={args.routing})...")
    ryu_proc = subprocess.Popen(
        [RYU_BIN, "--observe-links", CONTROLLER_FILE],
        cwd=PROJECT_ROOT,
        env=ryu_env,
        stdout=ryu_log,
        stderr=subprocess.STDOUT,
    )

    net = None
    exit_code = 0

    try:
        if not wait_for_tcp_port("127.0.0.1", 6633, timeout=15.0, proc=ryu_proc):
            print(f"[FALHA] Controlador Ryu não abriu a porta 6633. Verifique {RYU_LOG_FILE}.")
            sys.exit(1)

        # 2. Instancia e inicia a topologia no Mininet
        print(f"[2/4] Instanciando topologia '{args.topology}' no Mininet (OpenFlow 1.3)...")
        net, meta = build_mininet_topology(args.topology)
        net.start()
        disable_ipv6(net)

        print(
            f"[3/4] Aguardando descoberta LLDP convergir "
            f"({meta['expected_nodes']} nós, {meta['expected_edges']} arestas direcionadas)..."
        )
        converged = wait_for_lldp_convergence(
            RYU_LOG_FILE,
            expected_nodes=meta["expected_nodes"],
            expected_edges=meta["expected_edges"],
            timeout=15.0,
        )
        if not converged:
            print(f"[Aviso] Timeout aguardando convergência total no log; prosseguindo assim mesmo.")
        else:
            print("      [OK] Grafo direcionado NetworkX 100% descoberto via LLDP!")

        # 3. FASE 1 — Conectividade normal (valida Passo 3: ARP Proxy + install_path)
        print("\n" + "-" * 72)
        print("  FASE 1: Teste de Conectividade Normal (net.pingAll)")
        print("-" * 72)
        packet_loss = net.pingAll(timeout="1")
        print(f"      Perda total no pingAll: {packet_loss:.1f}%")

        # Mostra na prática a distribuição de fluxos nas Flow Tables reais do OVS
        if args.topology == "spineleaf":
            s1_flows = count_ipv4_flows("s1")
            s2_flows = count_ipv4_flows("s2")
            print(
                f"      [Flow Tables OVS] Fluxos IPv4 instalados nos Spines -> "
                f"s1: {s1_flows} | s2: {s2_flows}"
            )
            if args.routing == "ospf":
                print("      (Esperado em OSPF: concentração no Spine s1 -> 30 vs 0)")
            else:
                print("      (Esperado em ECMP: balanceamento entre Spines -> 15 vs 15)")
        else:
            total_flows = sum(count_ipv4_flows(f"s{i}") for i in range(1, 10))
            print(f"      [Flow Tables OVS] Total de regras IPv4 instaladas nos 9 switches: {total_flows}")

        if packet_loss > 0.0:
            print("      [FALHA] FASE 1 falhou: houve perda de pacotes no pingAll!")
            exit_code = 1
        else:
            print("      [PASSOU] FASE 1: 0% de perda sem broadcast storm!")

        # 4. FASE 2 — Queda de enlace (teste RED antes do Passo 5, GREEN após o Passo 5)
        if args.test_failover:
            sw_a, sw_b = meta["fail_link"]
            print("\n" + "-" * 72)
            print(f"  FASE 2: Teste de Tolerância a Falhas — derrubando enlace {sw_a} <-> {sw_b}")
            print("-" * 72)
            net.configLinkStatus(sw_a, sw_b, "down")
            time.sleep(1.5)

            all_recovered = True
            for host_name, dst_ip in meta["fail_checks"]:
                src_host = net.get(host_name)
                ok, loss = ping_host(src_host, dst_ip, count=3, timeout=1)
                status = "OK" if ok else "FALHOU"
                print(f"      Ping pós-falha {host_name} ({src_host.IP()}) -> {dst_ip}: {status} (perda: {loss:.0f}%)")
                if not ok:
                    all_recovered = False
                    stale = dump_matching_flows(sw_a, src_host.IP(), dst_ip)
                    if stale:
                        print(f"        ↳ Regra obsoleta ainda presa em {sw_a}: {stale[0]}")

            if all_recovered:
                print("      [PASSOU] FASE 2: Rede reconvergiu automaticamente após a queda do enlace!")
            else:
                print(
                    "      [FALHA ESPERADA ANTES DO PASSO 5] Sem EventOFPPortStatus + OFPFC_DELETE,\n"
                    "      as regras antigas continuam apontando para a porta caída (buraco negro)!"
                )
                exit_code = 1

    finally:
        print("\n[4/4] Encerrando Mininet e controlador Ryu...")
        if net is not None:
            net.stop()
        ryu_proc.terminate()
        try:
            ryu_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ryu_proc.kill()
        ryu_log.close()
        cleanup()

    print(f"      Log completo do Ryu salvo em: {RYU_LOG_FILE}")
    print("=" * 72)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
