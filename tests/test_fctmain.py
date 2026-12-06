#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Testes Unitários do Passo 7 (Script Experimental fctmain.py)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Objetivo:
    Validar em memória (sem precisar de sudo ou Mininet) toda a lógica de
    parametrização, modelagem de topologias, montagem de comandos e orquestração
    de experimentos implementada em fctmain.py:
      1. parse_args(): interface CLI exigida (--topology, --routing, --exp),
         defaults científicos (5M, 5 Mbps núcleo, 20 Mbps host, falha em 12s)
         e rejeição de argumentos inválidos.
      2. get_topology_spec(): integridade matemática de Torus 3x3 (9 nós, 18 cabos,
         regularidade grau 4, falha s4<->s5) e Spine-Leaf (2 Spines x 6 Leafs,
         12 cabos bipartidos, hosts apenas nos Leafs, falha s3<->s1).
      3. build_bwm_ng_command() e summarize_flow_results(): formato CSV com `-a 2`
         e agregação estatística de FCT.
      4. run_all_to_all_iperf(): simulação de execução completa dos Experimentos 1
         (sem falha) e 2 (com chamada real a net.configLinkStatus(..., 'down')).

Execução:
    .venv-ryu/bin/python -m unittest discover -s tests -v
"""

import io
import os
import sys
import time
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace
import networkx as nx

# Garante que a raiz do repositório esteja no sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import fctmain


class FakeIperfProcess:
    """Simula um processo cliente Iperf que termina após `duration` segundos."""

    def __init__(self, cmd, duration=0.05, returncode=0):
        self.cmd = cmd
        self._end_time = time.monotonic() + duration
        self._returncode = returncode
        self.terminated = False

    def poll(self):
        if self.terminated:
            return -1
        if time.monotonic() >= self._end_time:
            return self._returncode
        return None

    def wait(self, timeout=None):
        return self._returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


class FakeHost:
    """Simula um host Mininet registrando todos os comandos iperf disparados."""

    def __init__(self, name, ip_addr, flow_duration=0.05):
        self.name = name
        self._ip = ip_addr
        self._flow_duration = flow_duration
        self.launched_cmds = []

    def IP(self):
        return self._ip

    def popen(self, cmd, **kwargs):
        self.launched_cmds.append(cmd)
        return FakeIperfProcess(cmd, duration=self._flow_duration)


class FakeMininet:
    """Simula a instância Mininet apenas com hosts e `configLinkStatus`."""

    def __init__(self, hosts):
        self.hosts = hosts
        self.link_status_calls = []

    def configLinkStatus(self, src, dst, status):
        self.link_status_calls.append((src, dst, status))


class TestParseArgs(unittest.TestCase):
    """Valida a interface CLI de fctmain.py exigida no enunciado."""

    def test_required_cli_examples_and_scientific_defaults(self):
        """
        Problema:
          O enunciado exige exatamente a invocação:
            sudo python fctmain.py --topology torus --routing ecmp --exp 1
            sudo python fctmain.py --topology spineleaf --routing ospf --exp 2
          e esperamos defaults bem calibrados (5M, 5 Mbps núcleo, 20 Mbps acesso,
          falha aos 12s, bwm-ng a cada 500 ms).
        """
        args1 = fctmain.parse_args(["--topology", "torus", "--routing", "ecmp", "--exp", "1"])
        # Assert 1: argumentos obrigatórios parseados corretamente
        self.assertEqual(args1.topology, "torus")
        self.assertEqual(args1.routing, "ecmp")
        self.assertEqual(args1.exp, 1)
        # Assert 2: defaults científicos aplicados
        self.assertEqual(args1.size, "5M")
        self.assertEqual(args1.bw, 5.0)
        self.assertEqual(args1.host_bw, 20.0)
        self.assertEqual(args1.fail_time, 12.0)
        self.assertEqual(args1.bwm_interval, 500)

        args2 = fctmain.parse_args(["--topology", "spineleaf", "--routing", "ospf", "--exp", "2"])
        # Assert 3: segundo exemplo do enunciado parseado corretamente
        self.assertEqual((args2.topology, args2.routing, args2.exp), ("spineleaf", "ospf", 2))

    def test_invalid_arguments_abort_cli(self):
        """
        Problema:
          Opções fora das especificadas (ex.: --exp 3, topologia ou roteamento inválidos)
          devem ser barradas imediatamente pelo argparse antes de tocar no Mininet.
        """
        # Assert: combinações inválidas encerram o parser com SystemExit
        for bad_argv in (
            ["--topology", "ring", "--routing", "ospf", "--exp", "1"],
            ["--topology", "torus", "--routing", "bgp", "--exp", "1"],
            ["--topology", "torus", "--routing", "ospf", "--exp", "3"],
            ["--topology", "torus", "--routing", "ospf"],  # faltando --exp
        ):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    fctmain.parse_args(bad_argv)


class TestTopologySpecs(unittest.TestCase):
    """Valida rigorosamente as 2 topologias fixas definidas na Seção 4 do enunciado."""

    def test_torus_3x3_specification(self):
        """
        Problema:
          A Topologia 1 (Torus 3x3) deve ter 9 switches (s1..s9), 9 hosts (h1..h9),
          exatamente 18 enlaces físicos distintos (36 direcionados), grau 4 em cada
          switch (fechamento em anel horizontal e vertical), diâmetro 2 e enlace de
          falha do Exp. 2 igual a ('s4', 's5').
        """
        spec = fctmain.get_topology_spec("torus")

        # Assert 1: contagens e metadados esperados
        self.assertEqual(len(spec["switches"]), 9)
        self.assertEqual(len(spec["hosts"]), 9)
        self.assertEqual(len(spec["inter_switch_links"]), 18)
        self.assertEqual(spec["expected_nodes"], 9)
        self.assertEqual(spec["expected_directed_edges"], 36)
        self.assertEqual(spec["fail_link"], ("s4", "s5"))

        # Constrói grafo NetworkX a partir da spec para verificar propriedades estruturais
        g = nx.Graph()
        g.add_nodes_from(spec["switches"])
        g.add_edges_from(spec["inter_switch_links"])

        # Assert 2: sem arestas duplicadas (18 arestas únicas), sem auto-laços, regular grau 4 e diâmetro 2
        self.assertEqual(g.number_of_edges(), 18)
        self.assertEqual(nx.number_of_selfloops(g), 0)
        for sw in spec["switches"]:
            self.assertEqual(g.degree(sw), 4)
        self.assertEqual(nx.diameter(g), 2)
        # Assert 3: o enlace de falha ('s4', 's5') existe na topologia
        self.assertTrue(g.has_edge("s4", "s5"))

    def test_spine_leaf_specification(self):
        """
        Problema:
          A Topologia 2 (Spine-Leaf) deve ter 2 Spines (s1, s2) e 6 Leafs (s3..s8),
          grafo bipartido completo (12 cabos = 24 direcionados), SEM links entre
          Spines nem entre Leafs, hosts conectados APENAS nos 6 Leafs, e enlace de
          falha do Exp. 2 igual a ('s3', 's1').
        """
        spec = fctmain.get_topology_spec("spineleaf")

        # Assert 1: contagens e metadados esperados
        self.assertEqual(len(spec["switches"]), 8)
        self.assertEqual(len(spec["hosts"]), 6)
        self.assertEqual(len(spec["inter_switch_links"]), 12)
        self.assertEqual(spec["expected_nodes"], 8)
        self.assertEqual(spec["expected_directed_edges"], 24)
        self.assertEqual(spec["fail_link"], ("s3", "s1"))

        g = nx.Graph()
        g.add_nodes_from(spec["switches"])
        g.add_edges_from(spec["inter_switch_links"])

        # Assert 2: Spines têm grau 6, Leafs têm grau 2, sem links Spine-Spine nem Leaf-Leaf
        self.assertFalse(g.has_edge("s1", "s2"))
        for sp in ("s1", "s2"):
            self.assertEqual(g.degree(sp), 6)
        for lf in ("s3", "s4", "s5", "s6", "s7", "s8"):
            self.assertEqual(g.degree(lf), 2)
        # Assert 3: nenhum host é acoplado diretamente aos Spines s1 ou s2
        attached_switches = {sw for _, sw, _, _ in spec["hosts"]}
        self.assertEqual(attached_switches, {"s3", "s4", "s5", "s6", "s7", "s8"})
        # Assert 4: o enlace de falha ('s3', 's1') existe na topologia
        self.assertTrue(g.has_edge("s3", "s1"))

    def test_unknown_topology_raises_value_error(self):
        """Problema: topologia desconhecida deve levantar ValueError explícito."""
        # Assert: erro claro se alguém chamar get_topology_spec com nome inválido
        with self.assertRaises(ValueError):
            fctmain.get_topology_spec("desconhecida")


class TestBwmNgAndFlowSummary(unittest.TestCase):
    """Valida a construção do comando bwm-ng e o sumarizador de métricas FCT."""

    def test_bwm_ng_command_uses_csv_and_all_interfaces_mode(self):
        """
        Problema:
          No Experimento 2, interfaces são derrubadas no meio da coleta. A flag
          `-a 2` do bwm-ng garante que interfaces down continuem registradas com 0,
          e `-o csv -C ,` garante leitura direta no Pandas/Matplotlib.
        """
        cmd = fctmain.build_bwm_ng_command("/tmp/teste.csv", interval_ms=500)

        # Assert: todas as flags críticas estão presentes no comando gerado
        self.assertEqual(cmd[0], "bwm-ng")
        self.assertIn("-o", cmd)
        self.assertEqual(cmd[cmd.index("-o") + 1], "csv")
        self.assertEqual(cmd[cmd.index("-u") + 1], "bits")
        self.assertEqual(cmd[cmd.index("-T") + 1], "rate")
        self.assertEqual(cmd[cmd.index("-t") + 1], "500")
        self.assertEqual(cmd[cmd.index("-C") + 1], ",")
        self.assertEqual(cmd[cmd.index("-a") + 1], "2")
        self.assertEqual(cmd[cmd.index("-F") + 1], "/tmp/teste.csv")

    def test_summarize_flow_results_computes_accurate_metrics(self):
        """
        Problema:
          O resumo JSON precisa contabilizar corretamente fluxos concluídos, falhos
          e estatísticas (total, média, mínimo e máximo) de FCT.
        """
        records = [
            {"src": "h1", "dst": "h2", "fct_s": 10.0, "exit_code": 0},
            {"src": "h2", "dst": "h1", "fct_s": 14.0, "exit_code": 0},
            {"src": "h1", "dst": "h3", "fct_s": 20.0, "exit_code": -1},
        ]
        summary = fctmain.summarize_flow_results(records, total_fct_s=20.12346)

        # Assert: separa fluxos ok vs falhos e calcula média/min/max apenas sobre concluídos
        self.assertEqual(summary["total_flows"], 3)
        self.assertEqual(summary["completed_flows"], 2)
        self.assertEqual(summary["failed_flows"], 1)
        self.assertEqual(summary["fct_seconds"], 20.1235)
        self.assertEqual(summary["avg_flow_fct_seconds"], 12.0)
        self.assertEqual(summary["min_flow_fct_seconds"], 10.0)
        self.assertEqual(summary["max_flow_fct_seconds"], 14.0)


class TestRunAllToAllIperfSimulation(unittest.TestCase):
    """Valida a orquestração de fluxos all-to-all e a injeção condicional de falha."""

    def test_exp1_runs_all_pairs_without_injecting_failure(self):
        """
        Problema:
          No Experimento 1 (FCT Clássico) com 3 hosts, devem ser disparados
          exatamente 3 * 2 = 6 clientes `iperf -c <dst> -p 5001 -n 5M` e
          nenhuma falha pode ser injetada via `configLinkStatus`.
        """
        hosts = [
            FakeHost("h1", "10.0.0.1", flow_duration=0.05),
            FakeHost("h2", "10.0.0.2", flow_duration=0.05),
            FakeHost("h3", "10.0.0.3", flow_duration=0.05),
        ]
        net = FakeMininet(hosts)
        args = SimpleNamespace(exp=1, size="5M", fail_time=0.02, max_wait=5.0)
        spec = fctmain.get_topology_spec("torus")

        res = fctmain.run_all_to_all_iperf(net, args, spec)

        # Assert 1: todos os 6 fluxos (3 * 2) foram lançados e concluídos com sucesso
        self.assertEqual(res["stats"]["total_flows"], 6)
        self.assertEqual(res["stats"]["completed_flows"], 6)
        self.assertEqual(res["stats"]["failed_flows"], 0)
        # Assert 2: nenhuma falha foi injetada no Experimento 1
        self.assertFalse(res["fail_injected"])
        self.assertIsNone(res["fail_unix_ts"])
        self.assertEqual(net.link_status_calls, [])

    def test_exp2_injects_link_failure_at_fail_time_and_records_timestamp(self):
        """
        Problema:
          No Experimento 2 (Reação a Falhas) sobre Torus 3x3, ao atingir `fail_time`
          o script deve invocar exatamente `net.configLinkStatus('s4', 's5', 'down')`
          uma única vez, registrar `fail_unix_ts` / `fail_elapsed_s` e aguardar
          a conclusão de todos os fluxos.
        """
        hosts = [
            FakeHost("h4", "10.0.0.4", flow_duration=0.25),
            FakeHost("h5", "10.0.0.5", flow_duration=0.25),
        ]
        net = FakeMininet(hosts)
        args = SimpleNamespace(exp=2, size="5M", fail_time=0.08, max_wait=5.0)
        spec = fctmain.get_topology_spec("torus")

        res = fctmain.run_all_to_all_iperf(net, args, spec)

        # Assert 1: falha foi injetada exatamente uma vez no enlace ('s4', 's5')
        self.assertTrue(res["fail_injected"])
        self.assertEqual(net.link_status_calls, [("s4", "s5", "down")])
        self.assertEqual(res["fail_link"], ["s4", "s5"])
        # Assert 2: timestamps exatos da falha foram gravados para plotagem nos gráficos
        self.assertIsNotNone(res["fail_unix_ts"])
        self.assertGreaterEqual(res["fail_elapsed_s"], 0.08)
        # Assert 3: todos os fluxos finalizaram após a injeção da falha
        self.assertEqual(res["stats"]["completed_flows"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
