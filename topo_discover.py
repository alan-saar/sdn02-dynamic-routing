#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Módulo: topo_discover.py
Descrição:
    Aplicação controladora desenvolvida no framework Ryu operando sobre OpenFlow 1.3.
    Evolui a descoberta dinâmica do Trabalho 01 para suportar modelagem em grafo
    direcionado (NetworkX) e cálculo de rotas OSPF e ECMP:
      1. Descoberta de switches e enlaces inter-switch via pacotes LLDP ('--observe-links').
      2. Descoberta passiva de hosts via interceptação de pacotes ARP (Packet-In).
      3. Manutenção em tempo real de um grafo direcionado NetworkX (nx.DiGraph)
         armazenando as portas de saída/entrada em cada aresta direcionada.
      4. Cálculo de rotas via OSPF (primeiro menor caminho) e ECMP (todos os menores
         caminhos com seleção determinística por função de hash inteira).
"""

import os
import zlib
import networkx as nx

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.topology import event
from ryu.topology.api import get_switch, get_link
from ryu.lib.packet import packet, arp, ethernet


def get_route_ecmp(switch_in, switch_out, paths):
    """
    Seleciona um caminho dentre todos os menores caminhos disponíveis (ECMP)
    por meio de uma função de hash inteira sobre o par (switch_in, switch_out).

    Parâmetros:
      - switch_in: identificador (DPID) do switch de origem.
      - switch_out: identificador (DPID) do switch de destino.
      - paths: iterável ou lista de caminhos (cada caminho é uma lista de DPIDs).

    Retorna:
      - Lista de DPIDs representando o caminho escolhido, ou None se não houver caminhos.
    """
    paths_list = list(paths) if paths else []
    path = None
    if paths_list:
        # CRC32 gera um inteiro determinístico entre execuções (ao contrário de hash()
        # em strings, que varia com PYTHONHASHSEED) e evita colisões triviais da soma
        # (ex: switch 1 + 4 == switch 2 + 3).
        key = f"{switch_in}->{switch_out}".encode("utf-8")
        hash_val = zlib.crc32(key)
        choice = hash_val % len(paths_list)
        path = sorted(paths_list)[choice]
    return path


class TopoDiscover(app_manager.RyuApp):
    """
    Controlador Ryu para Descoberta Dinâmica e Roteamento (OSPF / ECMP) em SDN.
    Opera estritamente sob a especificação OpenFlow versão 1.3.
    """
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(TopoDiscover, self).__init__(*args, **kwargs)
        # Referência da aplicação para consulta nas APIs de topologia do Ryu
        self.topology_api_app = self

        # Método de roteamento padrão configurável via variável de ambiente ROUTING_METHOD
        # Valores suportados: 'ospf' (padrão) ou 'ecmp'
        self.routing_method = os.environ.get("ROUTING_METHOD", "ospf").strip().lower()
        if self.routing_method not in ("ospf", "ecmp"):
            raise ValueError(
                f"Método de roteamento inválido: '{self.routing_method}'. Use 'ospf' ou 'ecmp'."
            )

        # Grafo direcionado NetworkX representando a topologia física em tempo real:
        # - Nós: DPIDs inteiros dos switches ativos (ex: 1, 2, ..., 9)
        # - Arestas direcionadas (u -> v): carregam {'port': porta_saida_em_u, 'dst_port': porta_entrada_em_v}
        self.graph = nx.DiGraph()

        # Registro de datapaths conectados: {dpid: datapath}
        self.datapaths = {}

        # Estruturas de dados auxiliares para exibição e acompanhamento da topologia:
        # self.switches: Lista ordenada de DPIDs (Datapath IDs) dos switches ativos
        self.switches = []
        # self.links: Lista de tuplas com enlaces direcionados (src_dpid, dst_dpid, src_port, dst_port)
        self.links = []
        # self.hosts: Dicionário mapeando IP do host -> {'mac': mac, 'dpid': dpid, 'port': in_port}
        self.hosts = {}

        # Contador de atualizações da topologia para log limpo
        self.topology_version = 0

        self.logger.info(
            "[Init] Controlador iniciado | Roteamento padrão: %s",
            self.routing_method.upper()
        )

    # =========================================================================
    # 1. Fase de Handshake e Instalação da Regra Table-Miss (OpenFlow 1.3)
    # =========================================================================
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        """
        Tratador disparado quando um switch conclui o handshake inicial com o controlador
        e responde com suas funcionalidades (OFPT_FEATURES_REPLY).

        Conceito Pedagógico:
            No OpenFlow 1.3, o comportamento padrão dos switches para pacotes que não dão match
            em nenhuma regra é descartá-los (drop), a menos que instalemos explicitamente a regra
            de prioridade 0 chamada 'Table-Miss Flow Entry'.
            Esta regra instrui o switch a desviar qualquer pacote não conhecido diretamente
            para o controlador através de uma mensagem Packet-In.
        """
        msg = ev.msg
        datapath = msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Registra o datapath e garante a presença do switch no grafo NetworkX
        self.datapaths[datapath.id] = datapath
        self.graph.add_node(datapath.id)

        # Cria uma regra de match vazia (corresponde a absolutamente qualquer pacote)
        match = parser.OFPMatch()

        # Define a ação: enviar o pacote integral ao controlador sem truncamento de buffer
        actions = [
            parser.OFPActionOutput(
                ofproto.OFPP_CONTROLLER,
                ofproto.OFPCML_NO_BUFFER
            )
        ]

        # Instala a regra Table-Miss na tabela 0 com a menor prioridade possível (0)
        self.add_flow(datapath, priority=0, match=match, actions=actions)

        # Regra explícita de alta prioridade para interceptar pacotes ARP (Gratuitous ARP / Request / Reply)
        # Garante que qualquer tráfego ARP seja desviado diretamente ao controlador para descoberta de hosts
        match_arp = parser.OFPMatch(eth_type=0x0806)
        self.add_flow(datapath, priority=10, match=match_arp, actions=actions)

        self.logger.info("[Handshake] Switch s%s conectado. Regras Table-Miss e ARP intercept instaladas.", datapath.id)

    def add_flow(self, datapath, priority, match, actions):
        """
        Função auxiliar para instalação de regras na Flow Table do switch via OFPFlowMod.
        """
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Instrução que aplica as ações imediatamente
        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]
        mod = parser.OFPFlowMod(
            datapath=datapath,
            priority=priority,
            match=match,
            instructions=inst
        )
        datapath.send_msg(mod)

    # =========================================================================
    # 2. Descoberta de Switches, Enlaces (LLDP) e Sincronização do Grafo NetworkX
    # =========================================================================
    def _sync_graph_switches(self, active_switches):
        """
        Sincroniza o conjunto de nós do grafo direcionado self.graph com os
        switches atualmente ativos na rede.
        """
        active_set = set(active_switches)
        current_set = set(self.graph.nodes())

        for dpid in active_set - current_set:
            self.graph.add_node(dpid)
        for dpid in current_set - active_set:
            self.graph.remove_node(dpid)
            self.datapaths.pop(dpid, None)

    def _sync_graph_links(self, active_links):
        """
        Sincroniza as arestas direcionadas de self.graph com os enlaces ativos.
        Cada aresta u -> v armazena:
          - port: porta física de saída no switch u (necessária para OFPActionOutput)
          - dst_port: porta física de chegada no switch v
        """
        active_edges = {}
        for src_dpid, dst_dpid, src_port, dst_port in active_links:
            active_edges[(src_dpid, dst_dpid)] = {
                'port': src_port,
                'dst_port': dst_port,
            }

        # Remove arestas que não existem mais
        for u, v in list(self.graph.edges()):
            if (u, v) not in active_edges:
                self.graph.remove_edge(u, v)

        # Adiciona ou atualiza atributos das arestas ativas
        for (u, v), attrs in active_edges.items():
            self.graph.add_edge(u, v, port=attrs['port'], dst_port=attrs['dst_port'])

    @set_ev_cls(event.EventSwitchEnter)
    def _event_switch_enter_handler(self, ev):
        """
        Disparado quando um novo switch é detectado pelo subsistema de topologia do Ryu.
        """
        switch_list = get_switch(self.topology_api_app, None)
        for sw in switch_list:
            self.datapaths[sw.dp.id] = sw.dp

        novos_switches = sorted([switch.dp.id for switch in switch_list])

        if novos_switches != self.switches:
            self.switches = novos_switches
            self._sync_graph_switches(self.switches)
            self.logger.info("[Topologia] Switches ativos atualizados: %s (Total: %d)",
                             [f"s{dpid}" for dpid in self.switches], len(self.switches))
            self.print_full_topology()

    @set_ev_cls(event.EventSwitchLeave)
    def _event_switch_leave_handler(self, ev):
        """
        Disparado quando um switch se desconecta da rede.
        """
        switch_list = get_switch(self.topology_api_app, None)
        novos_switches = sorted([switch.dp.id for switch in switch_list])

        if novos_switches != self.switches:
            self.switches = novos_switches
            self._sync_graph_switches(self.switches)
            self.logger.info("[Topologia] Switch desconectado. Ativos: %s (Total: %d)",
                             [f"s{dpid}" for dpid in self.switches], len(self.switches))
            self.print_full_topology()

    @set_ev_cls(event.EventLinkAdd)
    def _event_link_add_handler(self, ev):
        """
        Disparado quando um novo enlace inter-switch é comprovado através da recepção
        de pacotes LLDP gerados pelo Ryu com a flag '--observe-links'.
        """
        link_list = get_link(self.topology_api_app, None)
        novos_links = [
            (link.src.dpid, link.dst.dpid, link.src.port_no, link.dst.port_no)
            for link in link_list
        ]

        if set(novos_links) != set(self.links):
            self.links = novos_links
            self._sync_graph_links(self.links)
            self.logger.info("[Topologia] Novo enlace comprovado via LLDP! Total de enlaces unidirecionais: %d",
                             len(self.links))
            self.print_full_topology()

    @set_ev_cls(event.EventLinkDelete)
    def _event_link_delete_handler(self, ev):
        """
        Disparado pelo subsistema de topologia do Ryu quando um enlace inter-switch
        deixa de responder via LLDP.
        """
        link_list = get_link(self.topology_api_app, None)
        novos_links = [
            (link.src.dpid, link.dst.dpid, link.src.port_no, link.dst.port_no)
            for link in link_list
        ]

        if set(novos_links) != set(self.links):
            self.links = novos_links
            self._sync_graph_links(self.links)
            self.logger.info("[Topologia] Enlace removido via LLDP! Total de enlaces unidirecionais: %d",
                             len(self.links))
            self.print_full_topology()

    # =========================================================================
    # 3. Algoritmos de Roteamento sobre o Grafo NetworkX (OSPF e ECMP)
    # =========================================================================
    def find_route(self, switch_in, switch_out, method=None):
        """
        Calcula a rota entre o switch de origem (switch_in) e o switch de destino
        (switch_out) sobre o grafo direcionado self.graph.

        Parâmetros:
          - switch_in: DPID do switch de entrada (origem).
          - switch_out: DPID do switch de saída (destino).
          - method: 'ospf' (primeiro menor caminho) ou 'ecmp' (múltiplos menores
                    caminhos com seleção por hash). Se omitido, usa self.routing_method.

        Retorna:
          - Lista ordenada de DPIDs [switch_in, ..., switch_out] ou None se não
            houver caminho válido no grafo.
        """
        routing = (method or self.routing_method).strip().lower()
        if routing not in ("ospf", "ecmp"):
            raise ValueError(
                f"Método de roteamento inválido: '{routing}'. Use 'ospf' ou 'ecmp'."
            )

        if switch_in not in self.graph or switch_out not in self.graph:
            self.logger.warning(
                "[Roteamento] Switch não encontrado no grafo (origem=%s, destino=%s).",
                switch_in, switch_out
            )
            return None

        if switch_in == switch_out:
            return [switch_in]

        try:
            if routing == "ospf":
                # OSPF: seleciona o primeiro menor caminho encontrado no grafo
                return nx.shortest_path(self.graph, source=switch_in, target=switch_out)

            # ECMP: enumera todos os menores caminhos de custo igual e escolhe via hash
            all_paths = list(
                nx.all_shortest_paths(self.graph, source=switch_in, target=switch_out)
            )
            return get_route_ecmp(switch_in, switch_out, all_paths)

        except nx.NetworkXNoPath:
            self.logger.warning(
                "[Roteamento] Sem caminho disponível entre s%s e s%s no grafo atual.",
                switch_in, switch_out
            )
            return None

    # =========================================================================
    # 4. Descoberta de Hosts via Gratuitous ARP (Packet-In)
    # =========================================================================
    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _packet_in_handler(self, ev):
        """
        Intercepta pacotes enviados pelos switches para o controlador via Packet-In.
        Utilizado especificamente para identificar hosts que emitem Gratuitous ARP.

        Conceito Pedagógico:
            Ao receber o Gratuitous ARP do host, o switch não faz flooding (o que geraria loops
            em topologias cíclicas). O switch desvia o pacote para o controlador.
            O controlador extrai o IP e o MAC da origem, descobre em qual switch e porta o host
            está conectado e armazena na estrutura self.hosts.
        """
        msg = ev.msg
        datapath = msg.datapath
        in_port = msg.match['in_port']

        # Desempacota o frame Ethernet e camadas superiores
        pkt = packet.Packet(msg.data)
        eth_pkt = pkt.get_protocol(ethernet.ethernet)
        arp_pkt = pkt.get_protocol(arp.arp)

        # Ignora pacotes LLDP (eles são consumidos pelo módulo ryu.topology.switches)
        if eth_pkt and eth_pkt.ethertype == 0x88CC:
            return

        # Processa pacotes ARP (Gratuitous ARP / Request / Reply)
        if arp_pkt:
            ip_src = arp_pkt.src_ip
            mac_src = arp_pkt.src_mac

            # Ignora IPs nulos ou inválidos
            if ip_src == "0.0.0.0":
                return

            host_key = ip_src
            info_atual = {'mac': mac_src, 'dpid': datapath.id, 'port': in_port}

            # Verifica se o host é novo ou se mudou de switch/porta
            if host_key not in self.hosts or self.hosts[host_key] != info_atual:
                self.hosts[host_key] = info_atual
                self.logger.info(
                    "[Host Descoberto] IP: %s | MAC: %s | Switch: s%s | Porta: %s",
                    ip_src, mac_src, datapath.id, in_port
                )
                # Atualiza a exibição da topologia completa
                self.print_full_topology()

    # =========================================================================
    # 5. Impressão Amigável e Consolidada da Topologia Completa
    # =========================================================================
    def print_full_topology(self):
        """
        Imprime no terminal uma visão consolidada, formatada e legível da topologia completa,
        contendo switches ativos, enlaces inter-switch, grafo NetworkX e hosts mapeados.
        """
        self.topology_version += 1

        # Consolida enlaces bidirecionais para exibição mais limpa
        # (ex: s1:port1 <===> s2:port2)
        bidirectional_links = set()
        for src_dpid, dst_dpid, src_p, dst_p in self.links:
            # Ordena a tupla para garantir simetria (u < v)
            if (src_dpid, src_p) <= (dst_dpid, dst_p):
                edge = (f"s{src_dpid}", src_p, f"s{dst_dpid}", dst_p)
            else:
                edge = (f"s{dst_dpid}", dst_p, f"s{src_dpid}", src_p)
            bidirectional_links.add(edge)

        sep = "=" * 68
        lines = []
        lines.append("")
        lines.append(sep)
        lines.append(
            f"  TOPOLOGIA MAPEADA PELO RYU (Atualização #{self.topology_version} | "
            f"Roteamento: {self.routing_method.upper()})"
        )
        lines.append(
            f"  Grafo NetworkX (DiGraph): {self.graph.number_of_nodes()} nós, "
            f"{self.graph.number_of_edges()} arestas direcionadas"
        )
        lines.append(sep)

        # Seção 1: Switches
        lines.append(f"[+] SWITCHES ATIVOS ({len(self.switches)}):")
        if self.switches:
            switch_str = ", ".join([f"s{dpid} (DPID: {dpid})" for dpid in self.switches])
            lines.append(f"    {switch_str}")
        else:
            lines.append("    (Nenhum switch conectado até o momento)")

        # Seção 2: Enlaces Inter-Switch
        lines.append("")
        lines.append(f"[+] ENLACES ENTRE SWITCHES (Descobertos via LLDP: {len(bidirectional_links)} físicos):")
        if bidirectional_links:
            for s_a, p_a, s_b, p_b in sorted(bidirectional_links):
                lines.append(f"    {s_a} (Porta {p_a}) <=====> {s_b} (Porta {p_b})")
        else:
            lines.append("    (Nenhum enlace inter-switch descoberto ainda)")

        # Seção 3: Servidores e Hosts
        lines.append("")
        lines.append(f"[+] HOSTS CONECTADOS (Descobertos via Gratuitous ARP: {len(self.hosts)}):")
        if self.hosts:
            # Ordena os hosts pelo IP para exibição consistente
            for ip in sorted(self.hosts.keys()):
                info = self.hosts[ip]
                lines.append(
                    f"    Host {ip} [MAC: {info['mac']}] ---> Switch s{info['dpid']}, Porta {info['port']}"
                )
        else:
            lines.append("    (Nenhum host detectado até o momento)")

        lines.append(sep)
        lines.append("")

        # Exibe a saída formatada de uma única vez no log
        self.logger.info("\n".join(lines))
