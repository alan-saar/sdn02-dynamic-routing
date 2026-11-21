#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Testes Automatizados do Passo 1 (Grafo NetworkX e Roteamento OSPF/ECMP)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Objetivo:
    Validar de forma isolada, rápida e determinística (sem precisar subir o Mininet)
    a camada de modelagem em grafo e roteamento implementada em topo_discover.py:
      1. Função get_route_ecmp(): determinismo, independência da ordem de descoberta
         LLDP, compatibilidade com geradores do NetworkX e balanceamento por hash.
      2. Sincronização de self.graph (nx.DiGraph): portas físicas assimétricas por
         sentido, remoção de enlaces e desconexão de switches.
      3. Casos de borda de find_route(): origem == destino, switch desconhecido,
         rede particionada (NetworkXNoPath), método inválido e variável ROUTING_METHOD.
      4. Roteamento OSPF vs. ECMP e recálculo após falha de enlace nas duas topologias
         obrigatórias do Trabalho 02: Spine-Leaf (2x6) e Malha 2D (Torus 3x3).

Execução:
    .venv-ryu/bin/python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from unittest.mock import patch
import networkx as nx

# Garante que a raiz do repositório esteja no sys.path para importar topo_discover.py
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from topo_discover import TopoDiscover, get_route_ecmp


def build_undirected_links(undirected_edges):
    """
    Simula a saída do subsistema LLDP do Ryu (get_link).

    Problema modelado:
      Um cabo físico entre dois switches (u, v) gera DOIS eventos/enlaces
      unidirecionais no Ryu: um no sentido u -> v e outro no sentido v -> u,
      cada qual com números de porta independentes em cada switch.

    Retorna:
      Lista de tuplas (src_dpid, dst_dpid, src_port, dst_port).
    """
    next_port = {}
    directed_links = []

    for u, v in undirected_edges:
        # Aloca a próxima porta livre no switch u e no switch v separadamente
        port_u = next_port.get(u, 1)
        next_port[u] = port_u + 1

        port_v = next_port.get(v, 1)
        next_port[v] = port_v + 1

        # Enlace no sentido u -> v (sai por port_u em u, chega em port_v em v)
        directed_links.append((u, v, port_u, port_v))
        # Enlace no sentido inverso v -> u (sai por port_v em v, chega em port_u em u)
        directed_links.append((v, u, port_v, port_u))

    return directed_links


def build_spine_leaf_topology():
    """
    Constrói a Topologia 2 do enunciado: Spine-Leaf (Datacenter simples).
      - 2 switches Spine (núcleo): s1 (DPID 1) e s2 (DPID 2).
      - 6 switches Leaf (borda):   s3 (DPID 3) até s8 (DPID 8).
      - Cada Leaf conecta-se diretamente a AMBOS os Spines (grafo bipartido completo).
      - Não há links Spine-Spine nem Leaf-Leaf.
      - Total: 8 switches, 12 cabos físicos = 24 arestas direcionadas.
    """
    spines = [1, 2]
    leafs = [3, 4, 5, 6, 7, 8]
    switches = spines + leafs
    undirected_edges = [(leaf, spine) for leaf in leafs for spine in spines]
    return switches, build_undirected_links(undirected_edges)


def build_torus_3x3_topology():
    """
    Constrói a Topologia 1 do enunciado: Malha 2D (Torus 3x3).
      s1 --- s2 --- s3  (extremidade direita liga em s1 formando anel horizontal)
       |      |      |
      s4 --- s5 --- s6  (extremidade direita liga em s4 formando anel horizontal)
       |      |      |
      s7 --- s8 --- s9  (extremidade direita liga em s7 formando anel horizontal)
      (extremidades verticais também fecham anéis: s1-s4-s7-s1, s2-s5-s8-s2, s3-s6-s9-s3)

    Total: 9 switches, cada um com 4 vizinhos (grau 4) -> 18 cabos físicos = 36 arestas direcionadas.
    """
    switches = list(range(1, 10))
    grid = [
        [1, 2, 3],
        [4, 5, 6],
        [7, 8, 9],
    ]
    undirected_edges = []
    for r in range(3):
        for c in range(3):
            u = grid[r][c]
            # Vizinho à direita com fechamento em anel (% 3 faz coluna 2 voltar para coluna 0)
            right = grid[r][(c + 1) % 3]
            # Vizinho abaixo com fechamento em anel (% 3 faz linha 2 voltar para linha 0)
            down = grid[(r + 1) % 3][c]
            undirected_edges.append((u, right))
            undirected_edges.append((u, down))

    return switches, build_undirected_links(undirected_edges)


class TestGetRouteEcmp(unittest.TestCase):
    """
    Testa isoladamente a função get_route_ecmp(switch_in, switch_out, paths).
    Em redes multipath, essa função decide qual dos caminhos de menor custo
    um fluxo (switch_in -> switch_out) irá utilizar.
    """

    def test_empty_paths_returns_none(self):
        """
        Problema:
          Se a topologia sofrer partição ou ainda estiver convergindo, a lista de
          caminhos candidatos pode chegar vazia (ou None, ou um gerador vazio).
          No trecho original do enunciado, `path` não era inicializado antes do `if`,
          o que causaria UnboundLocalError.
        """
        # Assert: em qualquer forma de entrada vazia, deve retornar None sem lançar exceção
        self.assertIsNone(get_route_ecmp(1, 2, []))
        self.assertIsNone(get_route_ecmp(1, 2, None))
        self.assertIsNone(get_route_ecmp(1, 2, (p for p in [])))

    def test_single_path_returns_it(self):
        """
        Problema:
          Quando existe apenas 1 menor caminho (ex.: após uma queda de enlace no
          Spine-Leaf), o cálculo `hash_val % 1` sempre resulta em índice 0 e deve
          devolver esse único caminho sem erro.
        """
        only_path = [3, 1, 5]
        # Assert: com apenas 1 candidato disponível, ele obrigatoriamente é o escolhido
        self.assertEqual(get_route_ecmp(3, 5, [only_path]), only_path)

    def test_deterministic_and_independent_of_input_order(self):
        """
        Problema:
          Pacotes LLDP chegam ao controlador em ordem não-determinística a cada
          execução do Mininet. Por isso, o NetworkX pode listar os menores caminhos
          como [[3, 1, 5], [3, 2, 5]] numa execução e [[3, 2, 5], [3, 1, 5]] na outra.
          O uso de `sorted(paths_list)` + hash CRC32 garante reprodutibilidade científica.
        """
        p1 = [3, 1, 5]
        p2 = [3, 2, 5]
        chosen_a = get_route_ecmp(3, 5, [p1, p2])
        chosen_b = get_route_ecmp(3, 5, [p2, p1])

        # Assert 1: inverter a ordem dos caminhos na entrada NÃO pode alterar a rota escolhida
        self.assertEqual(chosen_a, chosen_b)
        # Assert 2: a rota retornada deve ser efetivamente um dos caminhos válidos fornecidos
        self.assertIn(chosen_a, [p1, p2])

    def test_accepts_generator(self):
        """
        Problema:
          A função `nx.all_shortest_paths()` do NetworkX retorna um gerador Python,
          não uma lista. A função get_route_ecmp precisa converter iteráveis com `list()`
          antes de verificar `len()` e fazer `sorted()`.
        """
        gen = (p for p in [[3, 2, 5], [3, 1, 5]])
        chosen = get_route_ecmp(3, 5, gen)

        # Assert: o gerador é consumido corretamente e devolve um dos caminhos esperados
        self.assertIn(chosen, [[3, 1, 5], [3, 2, 5]])

    def test_distributes_pairs_across_equal_cost_paths(self):
        """
        Problema:
          Se a função de hash fosse degenerada (ex.: retornasse sempre números pares),
          `hash_val % 2` escolheria sempre o índice 0 e o ECMP se comportaria igual ao OSPF,
          sem balancear a carga entre os Spines.
        """
        spines_used = set()
        leafs = [3, 4, 5, 6, 7, 8]
        for src in leafs:
            for dst in leafs:
                if src == dst:
                    continue
                paths = [[src, 1, dst], [src, 2, dst]]
                chosen = get_route_ecmp(src, dst, paths)
                # O nó intermediário chosen[1] é o Spine escolhido (1 ou 2)
                spines_used.add(chosen[1])

        # Assert: ao percorrer todos os 30 pares Leaf->Leaf, ambos os Spines {1, 2} são usados
        self.assertEqual(spines_used, {1, 2})


class TestGraphSynchronization(unittest.TestCase):
    """
    Testa se self.graph (nx.DiGraph) e self.datapaths permanecem sincronizados
    conforme switches e enlaces entram ou saem da topologia descoberta.
    """

    def setUp(self):
        # Instancia o controlador Ryu diretamente em memória (sem precisar abrir socket TCP)
        self.app = TopoDiscover()

    def test_graph_is_directed_with_asymmetric_ports(self):
        """
        Problema:
          Em OpenFlow, um mesmo cabo físico conecta portas com numerações diferentes
          em cada extremidade (ex.: s1 porta 2 <-> s2 porta 1). Para instalar uma
          regra OFPActionOutput(out_port) no switch s1, precisamos saber qual porta
          sai de s1 rumo a s2, sem sobrescrever a porta que sai de s2 rumo a s1.
          É por isso que o grafo precisa ser DIRECIONADO (nx.DiGraph).
        """
        self.app._sync_graph_switches([1, 2])
        # Cabo físico: s1 (porta 2) <---> s2 (porta 1)
        links = [
            (1, 2, 2, 1),  # sentido s1 -> s2: sai pela porta 2, entra na porta 1
            (2, 1, 1, 2),  # sentido s2 -> s1: sai pela porta 1, entra na porta 2
        ]
        self.app._sync_graph_links(links)

        # Assert 1: o grafo interno deve ser estritamente um grafo direcionado (DiGraph)
        self.assertIsInstance(self.app.graph, nx.DiGraph)
        # Assert 2: os nós cadastrados correspondem exatamente aos DPIDs ativos
        self.assertEqual(set(self.app.graph.nodes()), {1, 2})
        # Assert 3: na aresta direcionada 1 -> 2, a porta de saída em s1 é 2 e a de chegada em s2 é 1
        self.assertEqual(self.app.graph[1][2]["port"], 2)
        self.assertEqual(self.app.graph[1][2]["dst_port"], 1)
        # Assert 4: na aresta oposta 2 -> 1, as portas são espelhadas (saída em s2 é 1, chegada em s1 é 2)
        self.assertEqual(self.app.graph[2][1]["port"], 1)
        self.assertEqual(self.app.graph[2][1]["dst_port"], 2)

    def test_remove_link_and_switch_updates_graph(self):
        """
        Problema:
          Quando um enlace cai (EventLinkDelete) ou um switch desconecta (EventSwitchLeave),
          arestas ou nós obsoletos NÃO podem permanecer no grafo; caso contrário, o
          NetworkX continuaria calculando rotas por caminhos quebrados (buraco negro).
        """
        self.app._sync_graph_switches([1, 2, 3])
        self.app.datapaths = {1: "dp1", 2: "dp2", 3: "dp3"}
        self.app._sync_graph_links([
            (1, 2, 1, 1),
            (2, 1, 1, 1),
            (2, 3, 2, 1),
            (3, 2, 1, 2),
        ])

        # Simula queda do enlace 2 <-> 3, mantendo apenas 1 <-> 2 ativo
        self.app._sync_graph_links([(1, 2, 1, 1), (2, 1, 1, 1)])
        # Assert 1: ambos os sentidos do enlace removido (2->3 e 3->2) devem sumir do grafo
        self.assertFalse(self.app.graph.has_edge(2, 3))
        self.assertFalse(self.app.graph.has_edge(3, 2))
        # Assert 2: o enlace saudável 1->2 deve permanecer intacto
        self.assertTrue(self.app.graph.has_edge(1, 2))

        # Simula desconexão do switch s3
        self.app._sync_graph_switches([1, 2])
        # Assert 3: s3 deve ser removido tanto do grafo quanto do dicionário self.datapaths
        self.assertNotIn(3, self.app.graph)
        self.assertNotIn(3, self.app.datapaths)


class TestFindRouteEdgeCases(unittest.TestCase):
    """
    Testa situações limite de find_route() para garantir que o controlador nunca
    quebre o loop de eventos do Ryu diante de topologias incompletas ou inválidas.
    """

    def setUp(self):
        self.app = TopoDiscover()
        # Topologia propositalmente desconexa: s1 <-> s2 ligados, mas s3 isolado
        self.app._sync_graph_switches([1, 2, 3])
        self.app._sync_graph_links([(1, 2, 1, 1), (2, 1, 1, 1)])

    def test_same_switch_returns_single_node(self):
        """
        Problema:
          Quando host de origem e host de destino estão conectados ao MESMO switch,
          não há saltos inter-switch. O controlador precisa receber [dpid] para
          instalar uma regra local (porta de entrada -> porta do host destino).
        """
        # Assert: rota de um switch para ele mesmo contém apenas o próprio DPID
        self.assertEqual(self.app.find_route(1, 1, method="ospf"), [1])
        self.assertEqual(self.app.find_route(1, 1, method="ecmp"), [1])

    def test_missing_switch_returns_none(self):
        """
        Problema:
          Um pacote pode chegar antes de todos os switches concluírem o handshake
          ou referenciar um switch já desconectado.
        """
        # Assert: consultar um DPID ausente (99) deve retornar None de forma segura
        self.assertIsNone(self.app.find_route(1, 99, method="ospf"))
        self.assertIsNone(self.app.find_route(99, 1, method="ecmp"))

    def test_disconnected_graph_returns_none(self):
        """
        Problema:
          Se a rede estiver particionada (neste teste, s3 não tem cabos para s1/s2),
          o NetworkX lança `nx.NetworkXNoPath`. O controlador deve capturar essa
          exceção e retornar None em vez de encerrar o processo Ryu.
        """
        # Assert: sem caminho entre s1 e s3, ambos os métodos retornam None
        self.assertIsNone(self.app.find_route(1, 3, method="ospf"))
        self.assertIsNone(self.app.find_route(1, 3, method="ecmp"))

    def test_invalid_method_raises_value_error(self):
        """
        Problema:
          Um erro de digitação no nome do algoritmo (ex.: 'bgp' em vez de 'ecmp')
          não deve cair silenciosamente num comportamento inesperado — deve falhar cedo.
        """
        # Assert: método desconhecido levanta ValueError explicitamente
        with self.assertRaises(ValueError):
            self.app.find_route(1, 2, method="bgp")

    def test_routing_method_env_var(self):
        """
        Problema:
          O script de experimentos inicia o Ryu com ROUTING_METHOD=ospf ou ecmp.
          Precisamos garantir que o construtor leia, normalize e valide essa variável.
        """
        # Assert 1: ROUTING_METHOD=ecmp configura o método padrão do controlador para 'ecmp'
        with patch.dict(os.environ, {"ROUTING_METHOD": "ecmp"}):
            app_ecmp = TopoDiscover()
            self.assertEqual(app_ecmp.routing_method, "ecmp")

        # Assert 2: valor inválido na variável de ambiente impede o controlador de subir errado
        with patch.dict(os.environ, {"ROUTING_METHOD": "invalido"}):
            with self.assertRaises(ValueError):
                TopoDiscover()


class TestSpineLeafRouting(unittest.TestCase):
    """
    Valida a Topologia 2 do enunciado: Spine-Leaf (2 Spines s1, s2 x 6 Leafs s3..s8).
    Essa topologia é ideal para contrastar OSPF e ECMP porque todo par de Leafs possui
    exatamente 2 caminhos mínimos simétricos: um via s1 e outro via s2.
    """

    def setUp(self):
        self.app = TopoDiscover()
        self.switches, self.links = build_spine_leaf_topology()
        self.app._sync_graph_switches(self.switches)
        self.app._sync_graph_links(self.links)

    def test_spine_leaf_structure(self):
        """
        Problema:
          Garantir que o grafo montado corresponde fielmente à especificação do
          enunciado (sem links faltando ou sobrando entre Spines ou entre Leafs).
        """
        # Assert 1: 2 Spines + 6 Leafs = 8 switches no total
        self.assertEqual(self.app.graph.number_of_nodes(), 8)
        # Assert 2: 6 Leafs * 2 Spines = 12 cabos físicos = 24 arestas direcionadas
        self.assertEqual(self.app.graph.number_of_edges(), 24)
        # Assert 3: cada Spine conecta-se aos 6 Leafs (grau de saída = 6)
        for spine in [1, 2]:
            self.assertEqual(self.app.graph.out_degree(spine), 6)
        # Assert 4: cada Leaf conecta-se apenas aos 2 Spines (grau de saída = 2)
        for leaf in [3, 4, 5, 6, 7, 8]:
            self.assertEqual(self.app.graph.out_degree(leaf), 2)

    def test_ospf_concentrates_while_ecmp_balances_across_spines(self):
        """
        Problema (coração teórico do Experimento 1):
          No tráfego "todos para todos" entre os 6 Leafs existem 6 * 5 = 30 pares
          ordenados (src, dst). Queremos comprovar que:
            - OSPF escolhe sempre o primeiro menor caminho (concentrando 100% do
              tráfego no Spine s1 e deixando o Spine s2 ocioso -> gargalo!).
            - ECMP usa a função de hash para dividir os fluxos entre s1 e s2,
              aproveitando a largura de banda agregada dos dois Spines.
        """
        leafs = [3, 4, 5, 6, 7, 8]
        ospf_spines = {1: 0, 2: 0}
        ecmp_spines = {1: 0, 2: 0}

        for src in leafs:
            for dst in leafs:
                if src == dst:
                    continue

                route_ospf = self.app.find_route(src, dst, method="ospf")
                route_ecmp = self.app.find_route(src, dst, method="ecmp")

                # Assert 1: toda rota Leaf -> Spine -> Leaf tem exatamente 3 nós (2 saltos)
                self.assertEqual(len(route_ospf), 3)
                self.assertEqual(len(route_ecmp), 3)
                # Assert 2: a rota realmente começa em src e termina em dst
                self.assertEqual((route_ospf[0], route_ospf[-1]), (src, dst))
                self.assertEqual((route_ecmp[0], route_ecmp[-1]), (src, dst))

                # Contabiliza qual Spine (nó do meio, índice 1) foi usado em cada método
                ospf_spines[route_ospf[1]] += 1
                ecmp_spines[route_ecmp[1]] += 1

        # Assert 3 (OSPF): todos os 30 pares vão pelo Spine s1 (30/0 -> gargalo clássico)
        self.assertEqual(ospf_spines[1], 30)
        self.assertEqual(ospf_spines[2], 0)

        # Assert 4 (ECMP): ambos os Spines recebem tráfego (na prática, 15 em s1 e 15 em s2)
        self.assertGreater(ecmp_spines[1], 0)
        self.assertGreater(ecmp_spines[2], 0)
        self.assertEqual(ecmp_spines[1] + ecmp_spines[2], 30)

    def test_reroute_after_exp2_link_failure_s3_s1(self):
        """
        Problema (base do Experimento 2 no Spine-Leaf):
          O enunciado exige derrubar o enlace entre um Leaf (s3) e o Spine 1 (s1)
          no meio do teste. Assim que esse enlace sai do grafo, o roteamento precisa
          desviar automaticamente todo o tráfego de s3 pelo Spine sobrevivente (s2).
        """
        # Remove ambos os sentidos da aresta física s3 <-> s1
        remaining_links = [
            link for link in self.links
            if not ((link[0] == 3 and link[1] == 1) or (link[0] == 1 and link[1] == 3))
        ]
        self.app._sync_graph_links(remaining_links)

        for dst in [4, 5, 6, 7, 8]:
            for method in ("ospf", "ecmp"):
                route = self.app.find_route(3, dst, method=method)
                # Assert 1: sem o link s3-s1, o único menor caminho possível passa por s2
                self.assertEqual(route, [3, 2, dst])
                # Assert 2: cada salto da nova rota possui a porta de saída mapeada no DiGraph
                for u, v in zip(route, route[1:]):
                    self.assertIn("port", self.app.graph[u][v])


class TestTorus3x3Routing(unittest.TestCase):
    """
    Valida a Topologia 1 do enunciado: Malha 2D (Torus 3x3, switches s1..s9).
    Por ser uma grade com bordas fechadas em anel, todo switch tem grau 4 e
    redundância em múltiplas direções.
    """

    def setUp(self):
        self.app = TopoDiscover()
        self.switches, self.links = build_torus_3x3_topology()
        self.app._sync_graph_switches(self.switches)
        self.app._sync_graph_links(self.links)

    def test_torus_structure_and_diameter(self):
        """
        Problema:
          Confirmar que o fechamento em anel (wrap-around) das linhas e colunas
          foi construído corretamente. Numa grade 3x3 SEM wrap-around, os cantos
          teriam grau 2 e diâmetro 4; COM wrap-around (Torus 3x3), todos os 9 nós
          são simétricos com grau 4 e diâmetro igual a 2 saltos.
        """
        # Assert 1: 9 switches na grade 3x3
        self.assertEqual(self.app.graph.number_of_nodes(), 9)
        # Assert 2: 9 nós * 4 vizinhos = 36 arestas direcionadas (18 cabos físicos)
        self.assertEqual(self.app.graph.number_of_edges(), 36)
        # Assert 3: regularidade total — todo switch tem exatamente 4 saídas e 4 entradas
        for sw in self.switches:
            self.assertEqual(self.app.graph.out_degree(sw), 4)
            self.assertEqual(self.app.graph.in_degree(sw), 4)
        # Assert 4: diâmetro 2 prova que qualquer switch alcança qualquer outro em 1 ou 2 saltos
        self.assertEqual(nx.diameter(self.app.graph), 2)

    def test_torus_shortest_paths_and_ecmp_diversity(self):
        """
        Problema:
          No Torus 3x3, existem 9 * 8 = 72 pares ordenados (u, v) com u != v:
            - 36 pares são vizinhos diretos (1 salto, caminho único).
            - 36 pares estão a 2 saltos (diagonais), e CADA UM possui exatamente
              2 menores caminhos distintos (ex.: s1->s5 pode ir via s2 ou via s4).
          Queremos provar que o ECMP realmente aproveita essa diversidade de caminhos.
        """
        two_hop_pairs = [
            (u, v) for u in self.switches for v in self.switches
            if u != v and not self.app.graph.has_edge(u, v)
        ]
        # Assert 1: exatamente 36 pares ordenados não-adjacentes (a 2 saltos de distância)
        self.assertEqual(len(two_hop_pairs), 36)

        ecmp_choice_indices = set()
        for src, dst in two_hop_pairs:
            all_shortest = sorted(nx.all_shortest_paths(self.app.graph, src, dst))
            # Assert 2: todo par a 2 saltos no Torus 3x3 possui exatamente 2 menores caminhos
            self.assertEqual(len(all_shortest), 2)

            route_ospf = self.app.find_route(src, dst, method="ospf")
            route_ecmp = self.app.find_route(src, dst, method="ecmp")

            # Assert 3: tanto OSPF quanto ECMP devolvem caminhos de custo mínimo (nunca subótimos)
            self.assertIn(route_ospf, all_shortest)
            self.assertIn(route_ecmp, all_shortest)
            ecmp_choice_indices.add(all_shortest.index(route_ecmp))

        # Assert 4: o ECMP seleciona tanto o índice 0 quanto o índice 1 (na prática, 18 e 18)
        self.assertEqual(ecmp_choice_indices, {0, 1})

    def test_reroute_after_exp2_link_failure_s4_s5(self):
        """
        Problema (base do Experimento 2 no Torus 3x3):
          O enunciado exige derrubar o enlace central s4 <-> s5.
          Antes da falha, s4 chega em s5 diretamente em 1 salto ([4, 5]).
          Com a queda de s4 <-> s5, o anel horizontal da linha do meio (s4-s5-s6-s4)
          oferece um desvio de apenas 2 saltos pelo enlace de fechamento: s4 -> s6 -> s5.
        """
        # Assert 1 (antes da falha): rota direta de 1 salto entre s4 e s5
        self.assertEqual(self.app.find_route(4, 5, method="ospf"), [4, 5])
        self.assertEqual(self.app.find_route(4, 5, method="ecmp"), [4, 5])

        # Simula a queda do enlace físico s4 <-> s5 (remove ambos os sentidos)
        remaining_links = [
            link for link in self.links
            if not ((link[0] == 4 and link[1] == 5) or (link[0] == 5 and link[1] == 4))
        ]
        self.app._sync_graph_links(remaining_links)

        for method in ("ospf", "ecmp"):
            route = self.app.find_route(4, 5, method=method)
            # Assert 2 (após a falha): converge para o menor desvio disponível [4, 6, 5]
            self.assertEqual(route, [4, 6, 5])
            # Assert 3: todas as arestas do caminho alternativo existem e têm porta física mapeada
            for u, v in zip(route, route[1:]):
                self.assertTrue(self.app.graph.has_edge(u, v))
                self.assertIn("port", self.app.graph[u][v])


if __name__ == "__main__":
    unittest.main(verbosity=2)
