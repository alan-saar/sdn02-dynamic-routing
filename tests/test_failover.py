#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Testes Unitários do Passo 5 (Tolerância a Falhas: EventOFPPortStatus + OFPFC_DELETE)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Objetivo:
    Validar em memória (com datapaths simulados e mensagens OpenFlow 1.3 reais)
    toda a lógica de tolerância a falhas adicionada no Passo 5 em topo_discover.py:
      1. delete_flow(): construção correta do OFPFlowMod com OFPFC_DELETE, table_id=0,
         out_group=OFPG_ANY e preservação de Table-Miss (priority=0) e ARP (priority=10).
      2. Queda de enlace no Spine-Leaf (s3 <-> s1):
         - remoção imediata dos dois sentidos no grafo direcionado;
         - limpeza cirúrgica em TODOS os switches da rota rompida (inclusive o switch
           a montante s4, evitando loop s4 <-> s1);
         - preservação integral de fluxos saudáveis que passam pelo Spine s2;
         - recálculo imediato para [4, 2, 3] no próximo pacote IPv4.
      3. Queda de enlace no Torus 3x3 (s4 <-> s5):
         - limpeza de fluxos [4, 5] e [5, 4] via OFPFC_DELETE;
         - recálculo imediato pelo anel horizontal [4, 6, 5] e volta [5, 6, 4].
      4. Blindagem self.down_ports contra cache LLDP obsoleto e restauração quando
         a porta volta a ficar UP.

Execução:
    .venv-ryu/bin/python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from types import SimpleNamespace

from ryu.ofproto import ofproto_v1_3, ofproto_v1_3_parser
from ryu.lib.packet import ether_types

# Garante que a raiz do repositório e a pasta tests estejam no sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (PROJECT_ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from topo_discover import TopoDiscover
from test_routing import build_spine_leaf_topology, build_torus_3x3_topology
from test_forwarding import FakeDatapath, build_ipv4_icmp_packet, build_packet_in_event


def build_port_status_event(datapath, port_no, reason=None, config=0, state=0):
    """
    Constrói um evento equivalente ao ofp_event.EventOFPPortStatus enviado pelo
    switch OVS quando uma interface física cai ou volta a subir.
    """
    if reason is None:
        reason = ofproto_v1_3.OFPPR_MODIFY
    desc = SimpleNamespace(port_no=port_no, config=config, state=state)
    msg = SimpleNamespace(datapath=datapath, reason=reason, desc=desc)
    return SimpleNamespace(msg=msg)


class TestDeleteFlowOpenFlow13(unittest.TestCase):
    """Valida a construção correta da mensagem OpenFlow 1.3 OFPFC_DELETE."""

    def test_delete_flow_sets_required_openflow13_fields(self):
        """
        Problema:
          No OpenFlow 1.3, uma mensagem OFPFC_DELETE sem `out_group=OFPG_ANY` pode
          falhar silenciosamente ao tentar apagar regras que não usam Group Tables.
          Além disso, usar match com eth_type=IPv4 garante que Table-Miss (vazio) e
          ARP (0x0806) nunca sejam removidos por acidente.
        """
        app = TopoDiscover()
        dp = FakeDatapath(1)
        match_ip = dp.ofproto_parser.OFPMatch(
            eth_type=ether_types.ETH_TYPE_IP,
            ipv4_src="10.0.0.4",
            ipv4_dst="10.0.0.5",
        )

        # Caso 1: out_port omitido -> deve preencher OFPP_ANY
        app.delete_flow(dp, match=match_ip)
        # Caso 2: out_port específico (porta 2 caída) -> deve filtrar pela porta 2
        app.delete_flow(dp, match=dp.ofproto_parser.OFPMatch(eth_type=ether_types.ETH_TYPE_IP), out_port=2)

        # Assert 1: 2 mensagens OFPFlowMod foram enviadas
        self.assertEqual(len(dp.sent_msgs), 2)

        msg_any, msg_port2 = dp.sent_msgs
        # Assert 2: primeira mensagem usa OFPFC_DELETE, table_id=0, OFPP_ANY e OFPG_ANY
        self.assertIsInstance(msg_any, ofproto_v1_3_parser.OFPFlowMod)
        self.assertEqual(msg_any.command, ofproto_v1_3.OFPFC_DELETE)
        self.assertEqual(msg_any.table_id, 0)
        self.assertEqual(msg_any.out_port, ofproto_v1_3.OFPP_ANY)
        self.assertEqual(msg_any.out_group, ofproto_v1_3.OFPG_ANY)
        self.assertEqual(msg_any.match["eth_type"], ether_types.ETH_TYPE_IP)
        self.assertEqual(msg_any.match["ipv4_src"], "10.0.0.4")
        self.assertEqual(msg_any.match["ipv4_dst"], "10.0.0.5")

        # Assert 3: segunda mensagem filtra especificamente out_port=2 mantendo eth_type=IPv4
        self.assertEqual(msg_port2.command, ofproto_v1_3.OFPFC_DELETE)
        self.assertEqual(msg_port2.out_port, 2)
        self.assertEqual(msg_port2.out_group, ofproto_v1_3.OFPG_ANY)
        self.assertEqual(msg_port2.match["eth_type"], ether_types.ETH_TYPE_IP)


class TestSpineLeafPortStatusFailover(unittest.TestCase):
    """
    Valida tolerância a falhas na Topologia 2 (Spine-Leaf) quando o cabo
    s3 <-> s1 cai no meio do tráfego (Experimento 2).
    """

    def setUp(self):
        self.app = TopoDiscover()
        self.app.routing_method = "ospf"
        self.switches, self.links = build_spine_leaf_topology()
        self.app._sync_graph_switches(self.switches)
        self.app._sync_graph_links(self.links)
        for dpid in self.switches:
            self.app.datapaths[dpid] = FakeDatapath(dpid)

        # Hosts conectados nos Leafs (porta de acesso 10)
        for leaf in [3, 4, 5, 6]:
            self.app._register_host(
                f"10.0.0.{leaf}", f"00:00:00:00:00:{leaf:02x}", dpid=leaf, port_no=10
            )

        # Instala fluxo AFETADO (h4 <-> h3 via Spine s1 -> usa o cabo s3 <-> s1)
        self.app.install_path([4, 1, 3], "10.0.0.4", "10.0.0.3", dst_host_port=10)
        self.app.install_path([3, 1, 4], "10.0.0.3", "10.0.0.4", dst_host_port=10)
        # Instala fluxo SAUDÁVEL (h5 -> h6 via Spine s2 -> NÃO usa o cabo s3 <-> s1)
        self.app.install_path([5, 2, 6], "10.0.0.5", "10.0.0.6", dst_host_port=10)

        # Limpa histórico de mensagens iniciais para observar apenas as mensagens pós-falha
        for dp in self.app.datapaths.values():
            dp.sent_msgs.clear()

    def test_port_down_s3_s1_purges_upstream_s4_preserves_healthy_flow_and_reroutes(self):
        """
        Problema:
          Quando o cabo s3 <-> s1 cai no Spine-Leaf, o switch a montante s4 ainda
          tem o cabo s4 <-> s1 UP. Se o controlador apagasse regras apenas em s1 e s3,
          s4 continuaria enviando h4 -> h3 para s1 (causando loop s4 <-> s1).
          Além disso, o fluxo saudável h5 -> h6 (via Spine s2) NÃO deve ser tocado.
        """
        port_s3_to_s1 = self.app.graph[3][1]["port"]

        # Dispara EventOFPPortStatus simulando LINK_DOWN na porta de s3 que liga em s1
        ev_down = build_port_status_event(
            self.app.datapaths[3],
            port_no=port_s3_to_s1,
            state=ofproto_v1_3.OFPPS_LINK_DOWN,
        )
        self.app._port_status_handler(ev_down)

        # Assert 1: ambos os sentidos (3->1 e 1->3) foram removidos do grafo imediatamente
        self.assertFalse(self.app.graph.has_edge(3, 1))
        self.assertFalse(self.app.graph.has_edge(1, 3))
        self.assertIn((3, port_s3_to_s1), self.app.down_ports)

        # Assert 2: fluxos rompidos (h4->h3 e h3->h4) saíram de self.installed_flows,
        #           enquanto o fluxo saudável (h5->h6 via s2) permanece intacto!
        self.assertNotIn(("10.0.0.4", "10.0.0.3"), self.app.installed_flows)
        self.assertNotIn(("10.0.0.3", "10.0.0.4"), self.app.installed_flows)
        self.assertEqual(self.app.installed_flows[("10.0.0.5", "10.0.0.6")], [5, 2, 6])

        # Assert 3: o switch a montante s4 recebeu OFPFC_DELETE para ambos os sentidos de h4 <-> h3
        s4_deletes = [
            m for m in self.app.datapaths[4].sent_msgs
            if isinstance(m, ofproto_v1_3_parser.OFPFlowMod)
            and m.command == ofproto_v1_3.OFPFC_DELETE
        ]
        s4_deleted_pairs = {(m.match["ipv4_src"], m.match["ipv4_dst"]) for m in s4_deletes}
        self.assertEqual(
            s4_deleted_pairs,
            {("10.0.0.4", "10.0.0.3"), ("10.0.0.3", "10.0.0.4")},
        )

        # Assert 4: nenhum switch do fluxo saudável (s5, s2, s6) recebeu OFPFC_DELETE
        for healthy_dpid in (5, 2, 6):
            self.assertEqual(len(self.app.datapaths[healthy_dpid].sent_msgs), 0)

        # Simula a chegada do próximo pacote de h4 -> h3 em s4 (cai em Table-Miss após limpeza)
        for dp in self.app.datapaths.values():
            dp.sent_msgs.clear()

        raw_pkt = build_ipv4_icmp_packet(
            src_mac="00:00:00:00:00:04",
            src_ip="10.0.0.4",
            dst_mac="00:00:00:00:00:03",
            dst_ip="10.0.0.3",
        )
        self.app._packet_in_handler(build_packet_in_event(self.app.datapaths[4], 10, raw_pkt))

        # Assert 5: a rede recalculou imediatamente passando pelo Spine sobrevivente s2 ([4, 2, 3])
        self.assertEqual(self.app.installed_flows[("10.0.0.4", "10.0.0.3")], [4, 2, 3])
        self.assertEqual(self.app.installed_flows[("10.0.0.3", "10.0.0.4")], [3, 2, 4])
        # Assert 6: o Spine s2 recebeu os novos OFPFlowMods e s1 não foi mais utilizado
        s2_adds = [
            m for m in self.app.datapaths[2].sent_msgs
            if isinstance(m, ofproto_v1_3_parser.OFPFlowMod)
            and m.command == ofproto_v1_3.OFPFC_ADD
        ]
        self.assertEqual(len(s2_adds), 2)
        self.assertEqual(len(self.app.datapaths[1].sent_msgs), 0)


class TestTorus3x3PortStatusFailover(unittest.TestCase):
    """
    Valida tolerância a falhas na Topologia 1 (Torus 3x3) quando o cabo central
    s4 <-> s5 cai (Experimento 2).
    """

    def setUp(self):
        self.app = TopoDiscover()
        self.app.routing_method = "ospf"
        self.switches, self.links = build_torus_3x3_topology()
        self.app._sync_graph_switches(self.switches)
        self.app._sync_graph_links(self.links)
        for dpid in self.switches:
            self.app.datapaths[dpid] = FakeDatapath(dpid)

        self.app._register_host("10.0.0.4", "00:00:00:00:00:04", dpid=4, port_no=10)
        self.app._register_host("10.0.0.5", "00:00:00:00:00:05", dpid=5, port_no=10)

        # Fluxo inicial direto (1 salto): [4, 5] e [5, 4]
        self.app.install_path([4, 5], "10.0.0.4", "10.0.0.5", dst_host_port=10)
        self.app.install_path([5, 4], "10.0.0.5", "10.0.0.4", dst_host_port=10)
        for dp in self.app.datapaths.values():
            dp.sent_msgs.clear()

    def test_port_down_s4_s5_clears_direct_flows_and_reroutes_via_s6_ring(self):
        """
        Problema:
          No Torus 3x3, antes da falha, h4 <-> h5 usa o enlace direto s4 <-> s5.
          Ao disparar OFPPC_PORT_DOWN em s4, ambos os sentidos (4->5 e 5->4) devem
          ser removidos do grafo e limpos via OFPFC_DELETE; no pacote seguinte, o
          controlador deve convergir pelo anel horizontal: [4, 6, 5] e [5, 6, 4].
        """
        port_s4_to_s5 = self.app.graph[4][5]["port"]
        ev_down = build_port_status_event(
            self.app.datapaths[4],
            port_no=port_s4_to_s5,
            config=ofproto_v1_3.OFPPC_PORT_DOWN,
        )
        self.app._port_status_handler(ev_down)

        # Assert 1: arestas 4->5 e 5->4 removidas e fluxos antigos limpos de self.installed_flows
        self.assertFalse(self.app.graph.has_edge(4, 5))
        self.assertFalse(self.app.graph.has_edge(5, 4))
        self.assertNotIn(("10.0.0.4", "10.0.0.5"), self.app.installed_flows)
        self.assertNotIn(("10.0.0.5", "10.0.0.4"), self.app.installed_flows)

        # Assert 2: tanto s4 quanto s5 receberam mensagens OFPFC_DELETE
        for dpid in (4, 5):
            deletes = [
                m for m in self.app.datapaths[dpid].sent_msgs
                if isinstance(m, ofproto_v1_3_parser.OFPFlowMod)
                and m.command == ofproto_v1_3.OFPFC_DELETE
            ]
            self.assertGreaterEqual(len(deletes), 2)

        # Novo pacote IPv4 h4 -> h5 dispara recálculo automático sobre o grafo atualizado
        raw_pkt = build_ipv4_icmp_packet(
            src_mac="00:00:00:00:00:04",
            src_ip="10.0.0.4",
            dst_mac="00:00:00:00:00:05",
            dst_ip="10.0.0.5",
        )
        self.app._packet_in_handler(build_packet_in_event(self.app.datapaths[4], 10, raw_pkt))

        # Assert 3: rotas recalculadas usam exatamente o desvio de 2 saltos via anel s6
        self.assertEqual(self.app.installed_flows[("10.0.0.4", "10.0.0.5")], [4, 6, 5])
        self.assertEqual(self.app.installed_flows[("10.0.0.5", "10.0.0.4")], [5, 6, 4])


class TestDownPortsShieldAndRecovery(unittest.TestCase):
    """Valida proteção contra cache LLDP obsoleto e restauração de porta UP."""

    def test_down_port_blocks_stale_lldp_and_recovers_on_port_up(self):
        """
        Problema:
          Logo após EventOFPPortStatus derrubar s1:p1, o cache interno `get_link()`
          do módulo LLDP do Ryu pode demorar alguns segundos para expirar o enlace.
          `self.down_ports` deve impedir que `_sync_graph_links()` reintroduza a aresta
          caída até que um novo EventOFPPortStatus confirme que a porta voltou a subir (UP).
        """
        app = TopoDiscover()
        links = [(1, 2, 1, 1), (2, 1, 1, 1)]
        app._sync_graph_switches([1, 2])
        app._sync_graph_links(links)
        app.datapaths = {1: FakeDatapath(1), 2: FakeDatapath(2)}

        # 1. Porta s1:p1 cai (OFPPR_DELETE)
        app._port_status_handler(
            build_port_status_event(app.datapaths[1], port_no=1, reason=ofproto_v1_3.OFPPR_DELETE)
        )
        self.assertFalse(app.graph.has_edge(1, 2))
        self.assertIn((1, 1), app.down_ports)

        # 2. Mesmo se o cache LLDP ainda listar (1, 2, 1, 1), _sync_graph_links deve ignorá-lo
        app._sync_graph_links(links)
        # Assert 1: aresta caída NÃO pode retornar ao grafo enquanto s1:p1 estiver em down_ports
        self.assertFalse(app.graph.has_edge(1, 2))
        self.assertFalse(app.graph.has_edge(2, 1))

        # 3. Porta s1:p1 volta a ficar UP (config=0, state=0, reason=OFPPR_MODIFY)
        app._port_status_handler(
            build_port_status_event(app.datapaths[1], port_no=1, reason=ofproto_v1_3.OFPPR_MODIFY)
        )
        # Assert 2: porta removida de self.down_ports
        self.assertNotIn((1, 1), app.down_ports)

        # 4. LLDP redescobre o enlace e _sync_graph_links volta a aceitá-lo normalmente
        app._sync_graph_links(links)
        # Assert 3: enlace restaurado nos dois sentidos
        self.assertTrue(app.graph.has_edge(1, 2))
        self.assertTrue(app.graph.has_edge(2, 1))

    def test_port_status_ignores_reserved_local_port(self):
        """
        Problema:
          Eventos na porta interna OFPP_LOCAL (> OFPP_MAX) não representam enlaces
          físicos e devem ser ignorados sem enviar mensagens OFPFC_DELETE.
        """
        app = TopoDiscover()
        dp = FakeDatapath(1)
        app.datapaths[1] = dp
        app._port_status_handler(
            build_port_status_event(
                dp,
                port_no=ofproto_v1_3.OFPP_LOCAL,
                state=ofproto_v1_3.OFPPS_LINK_DOWN,
            )
        )
        # Assert: nenhuma mensagem OpenFlow enviada e down_ports permanece vazio
        self.assertEqual(len(dp.sent_msgs), 0)
        self.assertEqual(len(app.down_ports), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
