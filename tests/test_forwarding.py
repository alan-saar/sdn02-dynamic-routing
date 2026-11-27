#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Testes Unitários do Passo 3 (install_path, ARP Proxy e Encaminhamento IPv4)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Objetivo:
    Validar em memória (com datapaths simulados e pacotes reais do ryu.lib.packet)
    toda a lógica de instalação de regras OpenFlow 1.3 e tratamento de pacotes
    adicionada no Passo 3 em topo_discover.py:
      1. install_path(): instalação em ordem reversa (destino -> origem), portas
         corretas a partir de self.graph e match por (ipv4_src, ipv4_dst).
      2. _register_host() / _is_host_port(): aprendizado seguro apenas em portas de borda.
      3. _handle_arp(): ARP Proxy para destinos conhecidos, flood exclusivo em portas
         de borda (sem loops) para destinos desconhecidos e unicast de ARP Reply.
      4. _handle_ipv4() e _packet_in_handler(): instalação bidirecional (ida e volta),
         Packet-Out do 1º pacote e descarte silencioso de LLDP/IPv6.

Execução:
    .venv-ryu/bin/python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from types import SimpleNamespace

from ryu.ofproto import ofproto_v1_3, ofproto_v1_3_parser
from ryu.lib.packet import packet, ethernet, arp, ipv4, icmp, ether_types

# Garante que a raiz do repositório esteja no sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from topo_discover import TopoDiscover
from test_routing import build_spine_leaf_topology


class FakeDatapath:
    """
    Simula um switch OpenFlow 1.3 (Datapath do Ryu) em memória.

    Por que usar um FakeDatapath?
      Permite testar as mensagens OpenFlow REAIS (OFPFlowMod e OFPPacketOut)
      construídas pelo parser oficial ofproto_v1_3_parser sem precisar subir
      switches OVS no kernel — gravando cada mensagem em `self.sent_msgs`
      na ordem exata em que o controlador chamou `datapath.send_msg(msg)`.
    """

    def __init__(self, dpid, ports=None):
        self.id = dpid
        self.ofproto = ofproto_v1_3
        self.ofproto_parser = ofproto_v1_3_parser
        self.ports = ports or {}
        self.sent_msgs = []

    def send_msg(self, msg):
        self.sent_msgs.append(msg)


def make_port(port_no, link_down=False):
    """Cria um descritor simples de porta OpenFlow (ativa ou fisicamente caída)."""
    state = ofproto_v1_3.OFPPS_LINK_DOWN if link_down else 0
    return SimpleNamespace(port_no=port_no, state=state)


def build_arp_packet(opcode, src_mac, src_ip, dst_mac, dst_ip):
    """Constrói os bytes reais de um quadro Ethernet + ARP."""
    pkt = packet.Packet()
    pkt.add_protocol(ethernet.ethernet(
        ethertype=ether_types.ETH_TYPE_ARP,
        src=src_mac,
        dst=dst_mac,
    ))
    pkt.add_protocol(arp.arp(
        opcode=opcode,
        src_mac=src_mac,
        src_ip=src_ip,
        dst_mac=dst_mac,
        dst_ip=dst_ip,
    ))
    pkt.serialize()
    return pkt.data


def build_ipv4_icmp_packet(src_mac, src_ip, dst_mac, dst_ip):
    """Constrói os bytes reais de um quadro Ethernet + IPv4 + ICMP (ping)."""
    pkt = packet.Packet()
    pkt.add_protocol(ethernet.ethernet(
        ethertype=ether_types.ETH_TYPE_IP,
        src=src_mac,
        dst=dst_mac,
    ))
    pkt.add_protocol(ipv4.ipv4(src=src_ip, dst=dst_ip, proto=1))
    pkt.add_protocol(icmp.icmp())
    pkt.serialize()
    return pkt.data


def build_packet_in_event(datapath, in_port, raw_data):
    """Empacota um datapath, in_port e payload em um evento equivalente ao EventOFPPacketIn."""
    msg = SimpleNamespace(
        datapath=datapath,
        match={"in_port": in_port},
        data=raw_data,
    )
    return SimpleNamespace(msg=msg)


class TestInstallPath(unittest.TestCase):
    """Valida a instalação proativa de regras OpenFlow 1.3 ao longo de um caminho."""

    def setUp(self):
        self.app = TopoDiscover()
        # Registra a ordem global de instalação entre switches para validar a ordem reversa
        self.global_install_order = []

        # Topologia linear simples de 3 switches:
        #   h1 --(p9)-- s1 --(p1)<-->(p2)-- s2 --(p3)<-->(p4)-- s3 --(p8)-- h3
        self.switches = [1, 2, 3]
        self.links = [
            (1, 2, 1, 2), (2, 1, 2, 1),
            (2, 3, 3, 4), (3, 2, 4, 3),
        ]
        self.app._sync_graph_switches(self.switches)
        self.app._sync_graph_links(self.links)

        for dpid in self.switches:
            dp = FakeDatapath(dpid)
            orig_send = dp.send_msg

            def _tracked_send(msg, _dpid=dpid, _orig=orig_send):
                self.global_install_order.append(_dpid)
                _orig(msg)

            dp.send_msg = _tracked_send
            self.app.datapaths[dpid] = dp

    def test_install_path_reverse_order_and_correct_ports(self):
        """
        Problema:
          Ao instalar uma rota [1, 2, 3] para 10.0.0.1 -> 10.0.0.3 (host na porta 8 de s3),
          cada switch deve receber um OFPFlowMod com:
            - prioridade PRIORITY_IPV4_FLOW (20),
            - match em eth_type=IPv4, ipv4_src='10.0.0.1' e ipv4_dst='10.0.0.3',
            - out_port correta (s3->p8, s2->p3, s1->p1),
            - enviados em ORDEM REVERSA [3, 2, 1] para evitar race condition no 1º pacote.
        """
        first_hop_port = self.app.install_path(
            path=[1, 2, 3],
            src_ip="10.0.0.1",
            dst_ip="10.0.0.3",
            dst_host_port=8,
        )

        # Assert 1: o valor retornado é a porta de saída do 1º switch (s1 -> s2 usa porta 1)
        self.assertEqual(first_hop_port, 1)

        # Assert 2: as regras foram enviadas do destino para a origem: s3, depois s2, depois s1
        self.assertEqual(self.global_install_order, [3, 2, 1])

        # Assert 3: verifica o conteúdo exato do OFPFlowMod instalado em cada switch
        expected_out_ports = {1: 1, 2: 3, 3: 8}
        for dpid, expected_port in expected_out_ports.items():
            msgs = self.app.datapaths[dpid].sent_msgs
            self.assertEqual(len(msgs), 1)
            flow_mod = msgs[0]
            self.assertIsInstance(flow_mod, ofproto_v1_3_parser.OFPFlowMod)
            self.assertEqual(flow_mod.priority, self.app.PRIORITY_IPV4_FLOW)
            self.assertEqual(flow_mod.match["eth_type"], ether_types.ETH_TYPE_IP)
            self.assertEqual(flow_mod.match["ipv4_src"], "10.0.0.1")
            self.assertEqual(flow_mod.match["ipv4_dst"], "10.0.0.3")
            actions = flow_mod.instructions[0].actions
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0].port, expected_port)

    def test_install_path_single_switch(self):
        """
        Problema:
          Quando origem e destino estão no mesmo switch (path = [2]), install_path
          deve instalar apenas uma regra local apontando direto para dst_host_port.
        """
        out_port = self.app.install_path(
            path=[2],
            src_ip="10.0.0.2",
            dst_ip="10.0.0.20",
            dst_host_port=7,
        )
        # Assert 1: retorna a própria porta de acesso do host destino (7)
        self.assertEqual(out_port, 7)
        # Assert 2: apenas o switch s2 recebeu um OFPFlowMod
        self.assertEqual(self.global_install_order, [2])
        self.assertEqual(self.app.datapaths[2].sent_msgs[0].instructions[0].actions[0].port, 7)

    def test_install_path_aborts_cleanly_if_edge_or_datapath_missing(self):
        """
        Problema:
          Se uma aresta caiu ou um datapath desconectou entre find_route() e install_path(),
          nenhuma regra parcial deve ser enviada e o retorno deve ser None.
        """
        # Assert 1: caminho vazio retorna None
        self.assertIsNone(self.app.install_path([], "10.0.0.1", "10.0.0.3", 8))

        # Assert 2: aresta 1 -> 3 não existe no grafo linear -> aborta sem instalar nada
        self.assertIsNone(self.app.install_path([1, 3], "10.0.0.1", "10.0.0.3", 8))
        self.assertEqual(self.global_install_order, [])

        # Assert 3: datapath 2 removido -> aborta sem instalar parcialmente em s1 ou s3
        del self.app.datapaths[2]
        self.assertIsNone(self.app.install_path([1, 2, 3], "10.0.0.1", "10.0.0.3", 8))
        self.assertEqual(self.global_install_order, [])


class TestArpProxyAndEdgeFlood(unittest.TestCase):
    """Valida aprendizado seguro de borda, ARP Proxy e flood sem loops em portas de borda."""

    def setUp(self):
        self.app = TopoDiscover()
        # Topologia com 2 switches ligados por s1(p1) <-> s2(p1):
        #   - s1 tem porta 1 (tronco), porta 2 (host h1), porta 3 (caída) e OFPP_LOCAL
        #   - s2 tem porta 1 (tronco), porta 2 (host h2) e OFPP_LOCAL
        self.app._sync_graph_switches([1, 2])
        self.app._sync_graph_links([(1, 2, 1, 1), (2, 1, 1, 1)])

        self.dp1 = FakeDatapath(1, ports={
            1: make_port(1),
            2: make_port(2),
            3: make_port(3, link_down=True),
            ofproto_v1_3.OFPP_LOCAL: make_port(ofproto_v1_3.OFPP_LOCAL),
        })
        self.dp2 = FakeDatapath(2, ports={
            1: make_port(1),
            2: make_port(2),
            ofproto_v1_3.OFPP_LOCAL: make_port(ofproto_v1_3.OFPP_LOCAL),
        })
        self.app.datapaths = {1: self.dp1, 2: self.dp2}

    def test_register_host_ignores_inter_switch_ports(self):
        """
        Problema:
          Um pacote originado em h1 (porta 2 de s1) que passe pela porta de tronco
          (porta 1 de s2) NÃO pode corromper self.hosts['10.0.0.1'] dizendo que h1 está em s2.
        """
        # Aprende h1 legitimamente na porta de borda (s1, porta 2)
        self.app._register_host("10.0.0.1", "00:00:00:00:00:01", dpid=1, port_no=2)
        # Tenta registrar o mesmo IP chegando por porta inter-switch (s2, porta 1)
        self.app._register_host("10.0.0.1", "00:00:00:00:00:01", dpid=2, port_no=1)

        # Assert: a localização de h1 continua intacta em s1, porta 2
        self.assertEqual(
            self.app.hosts["10.0.0.1"],
            {"mac": "00:00:00:00:00:01", "dpid": 1, "port": 2},
        )

    def test_arp_proxy_replies_directly_when_target_known(self):
        """
        Problema:
          Quando h1 pergunta "quem tem 10.0.0.2?" e o controlador JÁ conhece h2 em
          self.hosts, o Ryu deve fabricar e devolver um ARP Reply direto em s1(p2),
          sem gerar nenhum tráfego em s2 (zero broadcast).
        """
        self.app._register_host("10.0.0.2", "00:00:00:00:00:02", dpid=2, port_no=2)

        req_data = build_arp_packet(
            opcode=arp.ARP_REQUEST,
            src_mac="00:00:00:00:00:01",
            src_ip="10.0.0.1",
            dst_mac="ff:ff:ff:ff:ff:ff",
            dst_ip="10.0.0.2",
        )
        ev = build_packet_in_event(self.dp1, in_port=2, raw_data=req_data)
        self.app._packet_in_handler(ev)

        # Assert 1: h1 foi aprendido automaticamente ao enviar o ARP Request
        self.assertIn("10.0.0.1", self.app.hosts)
        # Assert 2: s2 não recebeu nenhum Packet-Out (zero flooding)
        self.assertEqual(len(self.dp2.sent_msgs), 0)
        # Assert 3: s1 recebeu exatamente 1 OFPPacketOut direcionado à porta 2 (h1)
        self.assertEqual(len(self.dp1.sent_msgs), 1)
        out_msg = self.dp1.sent_msgs[0]
        self.assertIsInstance(out_msg, ofproto_v1_3_parser.OFPPacketOut)
        self.assertEqual(out_msg.actions[0].port, 2)

        # Assert 4: o payload enviado é um ARP Reply válido informando o MAC de h2
        reply_pkt = packet.Packet(out_msg.data)
        reply_arp = reply_pkt.get_protocol(arp.arp)
        self.assertEqual(reply_arp.opcode, arp.ARP_REPLY)
        self.assertEqual(reply_arp.src_ip, "10.0.0.2")
        self.assertEqual(reply_arp.src_mac, "00:00:00:00:00:02")
        self.assertEqual(reply_arp.dst_ip, "10.0.0.1")
        self.assertEqual(reply_arp.dst_mac, "00:00:00:00:00:01")

    def test_arp_unknown_target_floods_only_active_edge_ports(self):
        """
        Problema:
          Quando h1 pergunta por 10.0.0.2 ainda DESCONHECIDO (ex.: início do pingAll),
          o controlador deve enviar o ARP Request APENAS pelas portas de borda ativas
          (aqui, apenas s2 porta 2), excluindo:
            - portas inter-switch (s1 p1 e s2 p1) -> garante zero loops,
            - a porta de origem do próprio h1 (s1 p2),
            - portas fisicamente caídas (s1 p3),
            - portas reservadas OFPP_LOCAL.
        """
        req_data = build_arp_packet(
            opcode=arp.ARP_REQUEST,
            src_mac="00:00:00:00:00:01",
            src_ip="10.0.0.1",
            dst_mac="ff:ff:ff:ff:ff:ff",
            dst_ip="10.0.0.2",
        )
        ev = build_packet_in_event(self.dp1, in_port=2, raw_data=req_data)
        self.app._packet_in_handler(ev)

        # Assert 1: s1 não emite nada (p1=tronco, p2=origem, p3=LINK_DOWN, LOCAL=reservada)
        self.assertEqual(len(self.dp1.sent_msgs), 0)
        # Assert 2: s2 emite o ARP Request APENAS na porta 2 (borda do host h2)
        self.assertEqual(len(self.dp2.sent_msgs), 1)
        self.assertEqual(self.dp2.sent_msgs[0].actions[0].port, 2)

    def test_arp_reply_forwarded_unicast_to_requester(self):
        """
        Problema:
          Quando o host desconhecido (h2) responde ao ARP Request com um ARP Reply,
          o controlador deve aprender h2 e encaminhar o ARP Reply em unicast direto
          para a porta de h1 (s1, porta 2).
        """
        self.app._register_host("10.0.0.1", "00:00:00:00:00:01", dpid=1, port_no=2)

        reply_data = build_arp_packet(
            opcode=arp.ARP_REPLY,
            src_mac="00:00:00:00:00:02",
            src_ip="10.0.0.2",
            dst_mac="00:00:00:00:00:01",
            dst_ip="10.0.0.1",
        )
        ev = build_packet_in_event(self.dp2, in_port=2, raw_data=reply_data)
        self.app._packet_in_handler(ev)

        # Assert 1: h2 agora está cadastrado em self.hosts
        self.assertEqual(self.app.hosts["10.0.0.2"]["dpid"], 2)
        # Assert 2: o ARP Reply foi entregue via Packet-Out exatamente em s1, porta 2
        self.assertEqual(len(self.dp1.sent_msgs), 1)
        self.assertEqual(self.dp1.sent_msgs[0].actions[0].port, 2)


class TestIpv4PacketInFlow(unittest.TestCase):
    """Valida o fluxo completo de um 1º pacote IPv4 na topologia Spine-Leaf."""

    def setUp(self):
        self.app = TopoDiscover()
        self.app.routing_method = "ospf"
        switches, links = build_spine_leaf_topology()
        self.app._sync_graph_switches(switches)
        self.app._sync_graph_links(links)
        for dpid in switches:
            self.app.datapaths[dpid] = FakeDatapath(dpid)

        # Conecta h3 (10.0.0.3) no Leaf s3 porta 10 e h5 (10.0.0.5) no Leaf s5 porta 10
        self.app._register_host("10.0.0.3", "00:00:00:00:00:03", dpid=3, port_no=10)
        self.app._register_host("10.0.0.5", "00:00:00:00:00:05", dpid=5, port_no=10)

    def test_first_ipv4_packet_installs_bidirectional_path_and_sends_packet_out(self):
        """
        Problema:
          Ao receber o 1º pacote IPv4 (ex.: ICMP Echo Request) de h3 para h5 em s3,
          o controlador sob OSPF deve:
            1. Instalar a rota de IDA [3, 1, 5] em s5, s1 e s3;
            2. Instalar proativamente a rota de VOLTA [5, 1, 3] em s3, s1 e s5;
            3. Despachar o pacote original via OFPPacketOut na porta de s3 que leva a s1;
            4. Não tocar no Spine ocioso s2 (sob OSPF).
        """
        raw_icmp = build_ipv4_icmp_packet(
            src_mac="00:00:00:00:00:03",
            src_ip="10.0.0.3",
            dst_mac="00:00:00:00:00:05",
            dst_ip="10.0.0.5",
        )
        ev = build_packet_in_event(self.app.datapaths[3], in_port=10, raw_data=raw_icmp)
        self.app._packet_in_handler(ev)

        # Assert 1: Spine s2 não recebeu nenhuma mensagem sob OSPF (toda rota passou por s1)
        self.assertEqual(len(self.app.datapaths[2].sent_msgs), 0)

        # Assert 2: Spine s1 recebeu 2 OFPFlowMods (um para ida 3->5, outro para volta 5->3)
        s1_flow_mods = [
            m for m in self.app.datapaths[1].sent_msgs
            if isinstance(m, ofproto_v1_3_parser.OFPFlowMod)
        ]
        self.assertEqual(len(s1_flow_mods), 2)
        pairs = {(m.match["ipv4_src"], m.match["ipv4_dst"]) for m in s1_flow_mods}
        self.assertEqual(pairs, {("10.0.0.3", "10.0.0.5"), ("10.0.0.5", "10.0.0.3")})

        # Assert 3: Leaf s3 recebeu 2 OFPFlowMods + 1 OFPPacketOut despachando o 1º pacote rumo a s1
        s3_packet_outs = [
            m for m in self.app.datapaths[3].sent_msgs
            if isinstance(m, ofproto_v1_3_parser.OFPPacketOut)
        ]
        self.assertEqual(len(s3_packet_outs), 1)
        expected_port_to_s1 = self.app.graph[3][1]["port"]
        self.assertEqual(s3_packet_outs[0].actions[0].port, expected_port_to_s1)

    def test_lldp_and_ipv6_packets_are_ignored(self):
        """
        Problema:
          Pacotes LLDP (0x88CC) pertencem ao módulo ryu.topology.switches e pacotes
          IPv6 (0x86DD) são ruído de descoberta de vizinhos (NDP). Nenhum deles deve
          gerar regras ou Packet-Outs no nosso handler.
        """
        for ethertype in (ether_types.ETH_TYPE_LLDP, ether_types.ETH_TYPE_IPV6):
            pkt = packet.Packet()
            pkt.add_protocol(ethernet.ethernet(
                ethertype=ethertype,
                src="00:00:00:00:00:03",
                dst="ff:ff:ff:ff:ff:ff",
            ))
            pkt.serialize()
            ev = build_packet_in_event(self.app.datapaths[3], in_port=10, raw_data=pkt.data)
            self.app._packet_in_handler(ev)

        # Assert: nenhum switch da rede recebeu mensagens em resposta a LLDP ou IPv6
        for dp in self.app.datapaths.values():
            self.assertEqual(len(dp.sent_msgs), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
