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
    direcionado (NetworkX), cálculo de rotas OSPF/ECMP e instalação dinâmica de fluxos:
      1. Descoberta de switches e enlaces inter-switch via pacotes LLDP ('--observe-links').
      2. Descoberta passiva de hosts e resolução ARP sem loops (ARP Proxy + flood apenas
         em portas de borda) via OpenFlow Packet-In.
      3. Manutenção em tempo real de um grafo direcionado NetworkX (nx.DiGraph)
         armazenando as portas de saída/entrada em cada aresta direcionada.
      4. Cálculo de rotas via OSPF (primeiro menor caminho) e ECMP (todos os menores
         caminhos com seleção determinística por função de hash inteira).
      5. Instalação proativa de regras de fluxo IPv4 ponta a ponta via install_path()
         e add_flow() (OpenFlow 1.3) em todos os switches do caminho.
      6. Tolerância a falhas em tempo real via EventOFPPortStatus: ao detectar porta DOWN,
         remove imediatamente o enlace rompido do grafo NetworkX, limpa cirurgicamente
         os fluxos rompidos (OFPFC_DELETE) em todos os switches da rota antiga e permite
         o recálculo imediato de rotas alternativas.

Analogia Pedagógica ("O Galpão e os Funcionários" — Evolução para o Trabalho 02):
    - O Controlador Ryu é o Gerente Geral na torre de controle, agora com um mapa
      completo em grafo direcionado (NetworkX) na parede mostrando cada sala (switch)
      e o número exato de cada tubo pneumático (porta física) de saída e chegada.
    - Os switches OVS são funcionários (Luiz em s1, Flávio em s2, ...) que obedecem
      estritamente à sua prancheta de instruções (Flow Table), sem pensar por conta própria.
    - Pacotes LLDP ('--observe-links') são os bilhetes coloridos que o Gerente manda
      soltar nos tubos para desenhar e manter atualizado o mapa das salas.
    - ARP Proxy: quando um cliente pergunta "qual o endereço físico (MAC) do ramal 10.0.0.5?",
      o Gerente consulta seu caderno de cadastro e responde direto pelo rádio — sem
      sair gritando pelos tubos (evitando tempestade de broadcast em anéis/ciclos).
    - OSPF vs. ECMP: quando existem dois caminhos de mesmo tamanho até o destino, o OSPF
      manda todo mundo sempre pelo primeiro corredor do mapa (congestionando-o), enquanto
      o ECMP usa um sorteio determinístico (hash) para dividir os clientes entre os corredores.
    - install_path(): o Gerente liga para cada funcionário da rota escolhida — de trás para
      frente, do destino até a origem — e dita a ordem permanente na prancheta (OFPFlowMod):
      "toda carta de 10.0.0.1 para 10.0.0.5, jogue direto no tubo X!". Depois disso, as
      próximas cartas voam pelos tubos na velocidade máxima sem incomodar o Gerente.
    - EventOFPPortStatus + OFPFC_DELETE (Tolerância a Falhas): se o tubo entre duas salas
      arrebentar no meio do expediente, o funcionário avisa o Gerente na mesma hora pelo
      rádio (PortStatus). O Gerente risca aquele tubo do mapa (remove a aresta do DiGraph)
      e manda apagar da prancheta de TODOS os funcionários afetados (OFPFC_DELETE) as
      ordens que passavam por aquele tubo quebrado. Na carta seguinte, o funcionário pede
      nova instrução e o Gerente calcula imediatamente uma rota alternativa intacta!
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
from ryu.lib.packet import packet, arp, ethernet, ipv4, ether_types


def get_route_ecmp(switch_in, switch_out, paths):
    """
    Seleciona um caminho dentre todos os menores caminhos disponíveis (ECMP)
    por meio de uma função de hash inteira sobre o par (switch_in, switch_out).

    Conceito Pedagógico (Balanceamento ECMP e Determinismo):
        No ECMP (Equal-Cost Multi-Path), quando há vários caminhos com o mesmo número
        mínimo de saltos (ex.: dois Spines no datacenter Spine-Leaf), queremos distribuir
        diferentes pares origem-destino entre eles para multiplicar a vazão agregada.
        Porém, a escolha precisa ser DETERMINÍSTICA para o mesmo par (switch_in, switch_out):
        se cada pacote do mesmo fluxo TCP fosse por um caminho diferente, os pacotes
        chegariam fora de ordem e o TCP reduziria drasticamente sua janela (queda de vazão).
        Por isso aplicamos um hash inteiro fixo (CRC32) + módulo (`% len(paths)`) sobre
        a lista ordenada (`sorted`) de caminhos.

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

        # Conjunto de portas inter-switch descobertas via LLDP: {(dpid, port_no)}
        # Usado para distinguir portas de tronco (switch-switch) de portas de borda (switch-host),
        # evitando aprender hosts em portas de tronco e garantindo ARP sem loops.
        self.inter_switch_ports = set()

        # Registro de fluxos IPv4 ativos instalados via install_path():
        # {(src_ip, dst_ip): [dpid_1, dpid_2, ..., dpid_k]}
        # Permite remoção cirúrgica (OFPFC_DELETE) em TODOS os switches de um fluxo
        # rompido — inclusive switches a montante que não tocam diretamente o cabo caído —
        # sem interromper fluxos saudáveis em outros enlaces.
        self.installed_flows = {}

        # Conjunto de portas reportadas como DOWN via EventOFPPortStatus: {(dpid, port_no)}
        # Impede que o cache LLDP de get_link() reintroduza uma aresta caída antes do timeout LLDP.
        self.down_ports = set()

        # Prioridades padronizadas na Flow Table 0 (OpenFlow 1.3)
        self.PRIORITY_TABLE_MISS = 0
        self.PRIORITY_ARP = 10
        self.PRIORITY_IPV4_FLOW = 20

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
        self.add_flow(datapath, priority=self.PRIORITY_TABLE_MISS, match=match, actions=actions)

        # Regra explícita para interceptar pacotes ARP (Gratuitous ARP / Request / Reply)
        # Garante que qualquer tráfego ARP seja desviado diretamente ao controlador para
        # descoberta de hosts e resolução via ARP Proxy (sem flooding em anéis/ciclos)
        match_arp = parser.OFPMatch(eth_type=ether_types.ETH_TYPE_ARP)
        self.add_flow(datapath, priority=self.PRIORITY_ARP, match=match_arp, actions=actions)

        self.logger.info("[Handshake] Switch s%s conectado. Regras Table-Miss e ARP intercept instaladas.", datapath.id)

    def add_flow(self, datapath, priority, match, actions,
                 idle_timeout=0, hard_timeout=0, buffer_id=None):
        """
        Função auxiliar para instalação de regras na Flow Table do switch via OFPFlowMod
        (OpenFlow 1.3).

        Conceito Pedagógico (Plano de Controle programando o Plano de Dados):
            Esta função é o momento em que o Gerente (Ryu) escreve uma regra permanente
            na prancheta (Flow Table) de um funcionário (switch OVS). Cada regra possui:
              - priority: em caso de múltiplas regras compatíveis, vence a de MAIOR valor
                (por isso IPv4=20 sobrepõe Table-Miss=0).
              - match: os critérios do cabeçalho do pacote que disparam a regra.
              - instructions (OFPIT_APPLY_ACTIONS): o que fazer imediatamente com o pacote
                (ex.: encaminhar para uma porta física ou enviar ao controlador).
              - idle_timeout / hard_timeout: tempo de expiração automática (0 = não expira
                por tempo, sendo removida apenas por comando explícito como OFPFC_DELETE).

        Parâmetros:
          - datapath: instância do switch OpenFlow de destino.
          - priority: prioridade da regra na tabela 0 (maior valor tem precedência).
          - match: objeto OFPMatch definindo os campos de casamento do pacote.
          - actions: lista de ações OpenFlow (ex.: [OFPActionOutput(out_port)]).
          - idle_timeout: segundos de ociosidade antes de expirar a regra (0 = permanente).
          - hard_timeout: tempo máximo absoluto de vida da regra em segundos (0 = permanente).
          - buffer_id: identificador do buffer no switch, se houver pacote aguardando.
        """
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Instrução que aplica as ações imediatamente no pipeline OpenFlow 1.3
        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]
        kwargs = {
            'datapath': datapath,
            'priority': priority,
            'match': match,
            'instructions': inst,
            'idle_timeout': idle_timeout,
            'hard_timeout': hard_timeout,
        }
        if buffer_id is not None and buffer_id != ofproto.OFP_NO_BUFFER:
            kwargs['buffer_id'] = buffer_id

        mod = parser.OFPFlowMod(**kwargs)
        datapath.send_msg(mod)

    def delete_flow(self, datapath, match, out_port=None):
        """
        Remove regras de fluxo da Flow Table 0 do switch via OFPFlowMod com
        comando OFPFC_DELETE (OpenFlow 1.3).

        Conceito Pedagógico (Por que OFPFC_DELETE é obrigatório em falhas?):
            Atualizar apenas o grafo NetworkX no controlador NÃO basta quando um
            cabo cai: as regras antigas gravadas na Flow Table do switch continuam
            ativas (especialmente com idle_timeout=0), jogando pacotes em direção à
            porta morta ("buraco negro").
            O comando OFPFC_DELETE (não-estrito) remove todas as regras da Tabela 0
            cujo match seja igual ou mais específico que `match` e cuja ação saia por
            `out_port` (ou qualquer porta se `out_port=OFPP_ANY`):
              - Match com eth_type=IPv4 (0x0800) remove SOMENTE regras IPv4,
                preservando intactas as regras Table-Miss (vazia, prioridade 0)
                e ARP intercept (eth_type=0x0806, prioridade 10).
              - No OpenFlow 1.3 é obrigatório informar `out_group=OFPG_ANY` para
                que o switch case regras que não usam Group Tables.
        """
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        mod = parser.OFPFlowMod(
            datapath=datapath,
            table_id=0,
            command=ofproto.OFPFC_DELETE,
            out_port=ofproto.OFPP_ANY if out_port is None else out_port,
            out_group=ofproto.OFPG_ANY,
            match=match
        )
        datapath.send_msg(mod)

    def _send_packet_out(self, datapath, out_port, data, in_port=None):
        """
        Envia um pacote diretamente pelo plano de dados de um switch via OFPPacketOut.

        Conceito Pedagógico (Diferença entre OFPFlowMod e OFPPacketOut):
            Enquanto `add_flow()` (OFPFlowMod) ensina o switch a tratar pacotes FUTUROS,
            `_send_packet_out()` (OFPPacketOut) dá uma ordem pontual para UM único pacote
            que está agora nas mãos do controlador (como o 1º pacote de um fluxo que veio
            por Packet-In sem buffer, ou um ARP Reply fabricado pelo ARP Proxy).
        """
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        src_port = ofproto.OFPP_CONTROLLER if in_port is None else in_port
        actions = [parser.OFPActionOutput(out_port)]
        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=src_port,
            actions=actions,
            data=data
        )
        datapath.send_msg(out)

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

        Conceito Pedagógico (Por que Grafo Direcionado + Conjunto de Portas de Tronco?):
            Um único cabo físico entre dois switches tem números de porta diferentes em
            cada extremidade (ex.: s1 porta 2 <-> s2 porta 1). Ao modelar como grafo
            direcionado (`nx.DiGraph`), cada sentido (u -> v e v -> u) guarda a porta
            exata de saída (`port`) e chegada (`dst_port`) daquele sentido.
            Simultaneamente, armazenamos todas essas portas em `self.inter_switch_ports`
            para separar claramente "portas de tronco" (ligam switches) de "portas de borda"
            (ligam hosts finais).
        """
        active_edges = {}
        filtered_links = []
        for src_dpid, dst_dpid, src_port, dst_port in active_links:
            # Ignora qualquer enlace cuja porta de origem ou destino esteja marcada como DOWN
            if (src_dpid, src_port) in self.down_ports or (dst_dpid, dst_port) in self.down_ports:
                continue
            filtered_links.append((src_dpid, dst_dpid, src_port, dst_port))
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

        # Atualiza o conjunto de portas inter-switch (troncos) conhecidas via LLDP
        ports = set()
        for src_dpid, dst_dpid, src_port, dst_port in filtered_links:
            ports.add((src_dpid, src_port))
            ports.add((dst_dpid, dst_port))
        self.inter_switch_ports = ports

    def _is_host_port(self, dpid, port_no):
        """
        Retorna True se (dpid, port_no) for uma porta de acesso (borda/host),
        isto é, não pertencer a nenhum enlace inter-switch conhecido via LLDP.

        Conceito Pedagógico:
            Sem esta verificação, um pacote originado em h1 (ligado a s1) que chegasse
            ao switch s5 por um cabo inter-switch faria o controlador acreditar erroneamente
            que h1 "mudou" para o switch s5, corrompendo a tabela self.hosts.
        """
        return (dpid, port_no) not in self.inter_switch_ports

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

        Conceito Pedagógico (OSPF vs. ECMP na Visão Global SDN):
            Em redes tradicionais, roteadores trocam mensagens distribuídas (LSAs) para
            convergir suas tabelas. Em SDN, o controlador já possui o grafo completo da
            rede em memória (`self.graph`), executando a busca de menor caminho de forma
            centralizada:
              - OSPF (`nx.shortest_path`): usa busca em largura (BFS) e devolve sempre o
                primeiro menor caminho encontrado — simples, porém tende a concentrar
                múltiplos fluxos no mesmo enlace/switch de núcleo (gargalo).
              - ECMP (`nx.all_shortest_paths` + `get_route_ecmp`): encontra TODOS os
                caminhos de menor custo (mesmo número de saltos) e escolhe um deles por
                hash, distribuindo a carga entre caminhos redundantes.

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
    # 4. Instalação Dinâmica de Caminhos (install_path) — OpenFlow 1.3
    # =========================================================================
    def install_path(self, path, src_ip, dst_ip, dst_host_port,
                     idle_timeout=0, hard_timeout=0):
        """
        Instala proativamente regras de fluxo OpenFlow 1.3 (OFPFlowMod) em TODOS os
        switches ao longo da rota `path` para o fluxo IPv4 direcionado (src_ip -> dst_ip).

        Conceito Pedagógico (Ordem Reversa de Instalação e Match Origem+Destino):
            1. Ordem reversa: as regras são instaladas do último switch (mais próximo ao
               destino) até o primeiro switch (mais próximo à origem). Isso evita condições
               de corrida: quando o primeiro pacote é liberado no switch de entrada via
               Packet-Out, todos os switches adiante no caminho já possuem a regra pronta
               em suas Flow Tables, evitando Packet-Ins redundantes em saltos intermediários.
            2. Match por (ipv4_src, ipv4_dst): casar origem E destino — em vez de apenas
               o destino — garante que dois fluxos vindos de switches diferentes que
               compartilhem um switch intermediário sob ECMP nunca sobrescrevam a regra
               um do outro.

        Parâmetros:
          - path: lista ordenada de DPIDs [s_in, ..., s_out] retornada por find_route().
          - src_ip: endereço IPv4 de origem (str, ex.: '10.0.0.1').
          - dst_ip: endereço IPv4 de destino (str, ex.: '10.0.0.5').
          - dst_host_port: porta física do switch final (path[-1]) ligada ao host destino.
          - idle_timeout / hard_timeout: tempos de expiração das regras (0 = permanente).

        Retorna:
          - out_port (int) no primeiro switch da rota (path[0]), útil para despachar
            imediatamente o pacote que disparou o Packet-In, ou None em caso de erro.
        """
        if not path:
            return None

        # Pré-computa a lista de (dpid, out_port) para cada salto da rota:
        # - Nos saltos intermediários (u -> v), out_port vem do grafo direcionado self.graph[u][v]['port']
        # - No último switch (path[-1]), out_port é a porta de acesso do host destino (dst_host_port)
        hop_instructions = []
        for idx, dpid in enumerate(path):
            if dpid not in self.datapaths:
                self.logger.warning(
                    "[InstallPath] Datapath s%s indisponível ao instalar rota %s.",
                    dpid, path
                )
                return None

            if idx == len(path) - 1:
                out_port = dst_host_port
            else:
                next_dpid = path[idx + 1]
                if not self.graph.has_edge(dpid, next_dpid):
                    self.logger.warning(
                        "[InstallPath] Aresta s%s -> s%s ausente no grafo ao instalar rota %s.",
                        dpid, next_dpid, path
                    )
                    return None
                out_port = self.graph[dpid][next_dpid]['port']

            hop_instructions.append((dpid, out_port))

        # Instala do último switch para o primeiro (ordem reversa)
        for dpid, out_port in reversed(hop_instructions):
            datapath = self.datapaths[dpid]
            parser = datapath.ofproto_parser
            match = parser.OFPMatch(
                eth_type=ether_types.ETH_TYPE_IP,
                ipv4_src=src_ip,
                ipv4_dst=dst_ip
            )
            actions = [parser.OFPActionOutput(out_port)]
            self.add_flow(
                datapath=datapath,
                priority=self.PRIORITY_IPV4_FLOW,
                match=match,
                actions=actions,
                idle_timeout=idle_timeout,
                hard_timeout=hard_timeout
            )

        # Registra a rota instalada para eventual limpeza cirúrgica via OFPFC_DELETE em falhas
        self.installed_flows[(src_ip, dst_ip)] = list(path)

        self.logger.info(
            "[InstallPath] Fluxo %s -> %s instalado (%s): %s",
            src_ip, dst_ip, self.routing_method.upper(),
            " -> ".join(f"s{dpid}(p{port})" for dpid, port in hop_instructions)
        )
        # Retorna a porta de saída do primeiro switch da rota
        return hop_instructions[0][1]

    # =========================================================================
    # 5. Tolerância a Falhas em Tempo Real (EventOFPPortStatus + OFPFC_DELETE)
    # =========================================================================
    def _path_uses_edge(self, path, u, v):
        """
        Retorna True se a rota `path` atravessa a aresta física {u, v} em qualquer
        um dos dois sentidos (u -> v ou v -> u).
        """
        for a, b in zip(path, path[1:]):
            if (a == u and b == v) or (a == v and b == u):
                return True
        return False

    def _purge_flows_for_broken_link(self, u, v, port_u=None, port_v=None):
        """
        Remove via OFPFC_DELETE todos os fluxos IPv4 que atravessavam o enlace
        rompido {u, v}, em TODOS os switches ao longo de cada rota afetada.

        Conceito Pedagógico (Por que limpar TAMBÉM switches a montante?):
            Considere no Spine-Leaf o fluxo h4 -> h3 pela rota [s4 -> s1 -> s3].
            Quando o cabo s3 <-> s1 cai, o cabo s4 <-> s1 continua de pé!
            Se enviássemos OFPFC_DELETE apenas para s1 e s3, o switch a montante s4
            continuaria enviando pacotes de h4 -> h3 para s1, criando desvios ineficientes
            ou até loops de encaminhamento (s4 <-> s1).
            Como mantemos `self.installed_flows`, localizamos cirurgicamente todos os
            fluxos que passavam por {u, v} e enviamos OFPFC_DELETE para TODOS os
            switches da rota antiga (inclusive s4), mantendo fluxos saudáveis intactos.
            Como rede de segurança adicional, também limpamos nos extremos (u, v)
            qualquer regra IPv4 que apontasse para a porta caída (`out_port`).
        """
        affected_flows = [
            (flow_key, list(path))
            for flow_key, path in list(self.installed_flows.items())
            if self._path_uses_edge(path, u, v)
        ]

        for (src_ip, dst_ip), old_path in affected_flows:
            for sw_dpid in old_path:
                dp = self.datapaths.get(sw_dpid)
                if dp is None:
                    continue
                parser = dp.ofproto_parser
                match = parser.OFPMatch(
                    eth_type=ether_types.ETH_TYPE_IP,
                    ipv4_src=src_ip,
                    ipv4_dst=dst_ip
                )
                self.delete_flow(dp, match=match)
            self.installed_flows.pop((src_ip, dst_ip), None)

        # Rede de segurança: purga nas duas pontas qualquer regra IPv4 que ainda saia pela porta caída
        for sw_dpid, broken_port in ((u, port_u), (v, port_v)):
            if broken_port is None:
                continue
            dp = self.datapaths.get(sw_dpid)
            if dp is None:
                continue
            parser = dp.ofproto_parser
            match_ip = parser.OFPMatch(eth_type=ether_types.ETH_TYPE_IP)
            self.delete_flow(dp, match=match_ip, out_port=broken_port)

        return len(affected_flows)

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def _port_status_handler(self, ev):
        """
        Reage instantaneamente a mudanças físicas/administrativas de porta nos switches
        (OFPT_PORT_STATUS — OpenFlow 1.3).

        Conceito Pedagógico (Reação Instantânea vs. Timeout LLDP):
            O evento EventLinkDelete (módulo de topologia do Ryu) depende da expiração
            de pacotes LLDP, o que pode levar vários segundos. Já o EventOFPPortStatus
            é disparado pelo próprio switch OVS no instante em que a interface cai
            (ex.: `net.configLinkStatus('s4', 's5', 'down')`).
            Ao detectar porta DOWN (OFPPR_DELETE, OFPPC_PORT_DOWN ou OFPPS_LINK_DOWN):
              1. Marca a porta em `self.down_ports`.
              2. Remove imediatamente AMBOS os sentidos (u -> v e v -> u) do grafo
                 `self.graph` (evitando instalar rota de volta sobre o cabo morto).
              3. Limpa os fluxos rompidos via `OFPFC_DELETE` em toda a rota afetada.
              4. O próximo pacote de cada fluxo cai em Table-Miss, dispara `find_route()`
                 no grafo atualizado e reconverge imediatamente por um caminho íntegro.
        """
        msg = ev.msg
        datapath = msg.datapath
        dpid = datapath.id
        ofproto = datapath.ofproto
        reason = msg.reason
        desc = msg.desc
        port_no = desc.port_no

        # Ignora portas reservadas (ex.: OFPP_LOCAL)
        if port_no > ofproto.OFPP_MAX:
            return

        is_port_down = (
            reason == ofproto.OFPPR_DELETE
            or bool(desc.config & ofproto.OFPPC_PORT_DOWN)
            or bool(desc.state & ofproto.OFPPS_LINK_DOWN)
        )

        if not is_port_down:
            if (dpid, port_no) in self.down_ports:
                self.down_ports.discard((dpid, port_no))
                self.logger.info(
                    "[PortStatus] Porta UP restaurada em s%s:p%s. Aguardando LLDP redescobrir enlace.",
                    dpid, port_no
                )
            return

        # Registra a porta como DOWN para blindar o grafo contra cache LLDP obsoleto
        self.down_ports.add((dpid, port_no))

        # Localiza no grafo direcionado qual vizinho estava conectado a (dpid, port_no)
        broken_neighbors = []
        if dpid in self.graph:
            for neighbor in list(self.graph.successors(dpid)):
                edge_data = self.graph[dpid][neighbor]
                if edge_data.get('port') == port_no:
                    broken_neighbors.append((neighbor, edge_data.get('dst_port')))

        if broken_neighbors:
            for neighbor, dst_port in broken_neighbors:
                # Remove ambos os sentidos da ligação física do grafo imediatamente
                if self.graph.has_edge(dpid, neighbor):
                    self.graph.remove_edge(dpid, neighbor)
                if self.graph.has_edge(neighbor, dpid):
                    self.graph.remove_edge(neighbor, dpid)

                # Atualiza self.links e self.inter_switch_ports de forma consistente
                self.links = [
                    lk for lk in self.links
                    if not (
                        (lk[0] == dpid and lk[1] == neighbor)
                        or (lk[0] == neighbor and lk[1] == dpid)
                    )
                ]
                self.inter_switch_ports.discard((dpid, port_no))
                if dst_port is not None:
                    self.inter_switch_ports.discard((neighbor, dst_port))

                purged = self._purge_flows_for_broken_link(
                    dpid, neighbor, port_u=port_no, port_v=dst_port
                )
                self.logger.warning(
                    "[Falha Detectada] Porta DOWN em s%s:p%s -> enlace s%s <-> s%s removido do grafo | "
                    "%d fluxo(s) rompido(s) limpo(s) via OFPFC_DELETE.",
                    dpid, port_no, dpid, neighbor, purged
                )
            self.print_full_topology()
        else:
            # Caso o lado oposto do cabo já tenha disparado o evento milissegundos antes
            # (ou seja uma porta de borda), garante limpeza local de regras que saiam por port_no
            parser = datapath.ofproto_parser
            match_ip = parser.OFPMatch(eth_type=ether_types.ETH_TYPE_IP)
            self.delete_flow(datapath, match=match_ip, out_port=port_no)
            self.logger.info(
                "[PortStatus] Porta DOWN em s%s:p%s (sem aresta ativa restante no grafo; "
                "limpeza local OFPFC_DELETE aplicada).",
                dpid, port_no
            )

    # =========================================================================
    # 6. Tratamento de Pacotes (ARP Proxy Sem Loops + Encaminhamento IPv4)
    # =========================================================================
    def _register_host(self, ip_addr, mac_addr, dpid, port_no):
        """
        Registra ou atualiza a localização de um host em self.hosts somente se
        o pacote tiver entrado por uma porta de acesso (não inter-switch).

        Conceito Pedagógico (Aprendizado Seguro de Borda):
            Associa o endereço IP de um host ao trio (MAC, switch de acesso, porta física).
            Ignora endereços inválidos ('0.0.0.0') e pacotes vindos de portas de tronco
            para manter o mapa de localização dos hosts íntegro mesmo com tráfego intenso.
        """
        if not ip_addr or ip_addr == "0.0.0.0":
            return
        if not self._is_host_port(dpid, port_no):
            return

        info_atual = {'mac': mac_addr, 'dpid': dpid, 'port': port_no}
        if ip_addr not in self.hosts or self.hosts[ip_addr] != info_atual:
            self.hosts[ip_addr] = info_atual
            self.logger.info(
                "[Host Descoberto] IP: %s | MAC: %s | Switch: s%s | Porta: %s",
                ip_addr, mac_addr, dpid, port_no
            )
            self.print_full_topology()

    def _send_arp_reply(self, datapath, out_port, src_mac, src_ip, dst_mac, dst_ip):
        """
        Constrói e envia um pacote ARP Reply diretamente ao host solicitante
        (ARP Proxy), eliminando a necessidade de flooding em topologias com ciclos.

        Conceito Pedagógico (ARP Proxy em SDN):
            Antes de enviar qualquer pacote IPv4 (ping ou Iperf), o host origem precisa
            descobrir o endereço MAC do IP destino via ARP. Como o controlador SDN já
            conhece o MAC do destino em `self.hosts`, o próprio controlador "fala em nome
            do destino", fabricando um quadro Ethernet + ARP Reply e entregando-o direto
            na porta do solicitante — sem gerar nenhum tráfego de broadcast na rede.
        """
        pkt = packet.Packet()
        pkt.add_protocol(ethernet.ethernet(
            ethertype=ether_types.ETH_TYPE_ARP,
            dst=dst_mac,
            src=src_mac
        ))
        pkt.add_protocol(arp.arp(
            opcode=arp.ARP_REPLY,
            src_mac=src_mac,
            src_ip=src_ip,
            dst_mac=dst_mac,
            dst_ip=dst_ip
        ))
        pkt.serialize()
        self._send_packet_out(datapath, out_port, pkt.data)

    def _flood_to_host_ports(self, data, exclude=None):
        """
        Envia um quadro ARP Request SOMENTE pelas portas de borda (host-facing)
        de todos os switches conectados, nunca por portas inter-switch.

        Conceito Pedagógico (Flood de Borda — Descoberta 100% Livre de Loops):
            No primeiro `pingAll`, um host (ex.: h1) pode procurar outro host (ex.: h5)
            que ainda nunca enviou nenhum pacote e, portanto, ainda não está em `self.hosts`.
            Se o switch fizesse `OFPP_FLOOD` tradicional, o pacote entraria nos ciclos do
            Torus 3x3 ou Spine-Leaf causando uma tempestade de broadcast (broadcast storm).
            Ao enviar o ARP Request exclusivamente pelas portas ligadas a hosts (nunca por
            cabos entre switches), nenhum ciclo físico é atravessado — alcançando h5 em
            um único passo sem risco de loop.
        """
        for dpid, dp in list(self.datapaths.items()):
            ofproto = dp.ofproto
            ports = getattr(dp, 'ports', {})
            for port_no, port in list(ports.items()):
                # Ignora portas reservadas (ex.: OFPP_LOCAL)
                if port_no > ofproto.OFPP_MAX:
                    continue
                # Não devolve o pacote pela mesma porta de onde o host o enviou
                if exclude is not None and (dpid, port_no) == exclude:
                    continue
                # Nunca envia por portas inter-switch (evita loops)
                if not self._is_host_port(dpid, port_no):
                    continue
                # Ignora portas fisicamente caídas
                if getattr(port, 'state', 0) & ofproto.OFPPS_LINK_DOWN:
                    continue
                self._send_packet_out(dp, port_no, data)

    def _handle_arp(self, datapath, in_port, arp_pkt, raw_data):
        """
        Processa pacotes ARP interceptados pelo controlador:
          1. Registra o host de origem em self.hosts (se veio de porta de borda).
          2. Gratuitous ARP (src_ip == dst_ip): apenas aprende o host.
          3. ARP Request:
             - Se o IP destino já está em self.hosts -> responde via ARP Proxy.
             - Caso contrário -> envia apenas nas portas de borda (flood sem loops).
          4. ARP Reply:
             - Encaminha em unicast diretamente à porta do host solicitante.

        Conceito Pedagógico:
            Centralizar todo o protocolo ARP no controlador substitui o comportamento
            broadcast da Camada 2 tradicional por um diretório global consultável em O(1),
            dispensando protocolos como Spanning Tree (STP) que desperdiçariam enlaces
            redundantes essenciais para o ECMP.
        """
        ip_src = arp_pkt.src_ip
        mac_src = arp_pkt.src_mac
        ip_dst = arp_pkt.dst_ip

        self._register_host(ip_src, mac_src, datapath.id, in_port)

        # Gratuitous ARP: objetivo é apenas anunciar presença ao controlador
        if ip_src == ip_dst:
            return

        if arp_pkt.opcode == arp.ARP_REQUEST:
            if ip_dst in self.hosts:
                dst_info = self.hosts[ip_dst]
                self._send_arp_reply(
                    datapath=datapath,
                    out_port=in_port,
                    src_mac=dst_info['mac'],
                    src_ip=ip_dst,
                    dst_mac=mac_src,
                    dst_ip=ip_src
                )
            else:
                self._flood_to_host_ports(raw_data, exclude=(datapath.id, in_port))

        elif arp_pkt.opcode == arp.ARP_REPLY:
            if ip_dst in self.hosts:
                dst_info = self.hosts[ip_dst]
                dst_dp = self.datapaths.get(dst_info['dpid'])
                if dst_dp is not None:
                    self._send_packet_out(dst_dp, dst_info['port'], raw_data)

    def _handle_ipv4(self, datapath, in_port, eth_pkt, ip_pkt, raw_data):
        """
        Processa o primeiro pacote IPv4 de um fluxo (recebido via Table-Miss):
          1. Aprende o host origem (se veio de porta de borda).
          2. Consulta o switch e a porta do host destino em self.hosts.
          3. Calcula a rota via find_route(src_dpid, dst_dpid) (OSPF ou ECMP).
          4. Instala proativamente as regras em toda a rota (ida e volta) com install_path().
          5. Despacha o pacote original via OFPPacketOut para evitar perda do 1º pacote.

        Conceito Pedagógico (Reativo no 1º Pacote, Proativo no Fluxo Completo):
            Apenas o PRIMEIRO pacote de um novo fluxo (ex.: 1º ICMP Echo Request ou
            TCP SYN do Iperf) aciona o plano de controle via Table-Miss. Imediatamente,
            o controlador programa TODOS os switches da rota de ida E também a rota de
            volta (evitando um segundo Packet-In no TCP SYN-ACK / ICMP Echo Reply) e
            libera o pacote original via Packet-Out. Todos os megabytes seguintes da
            transferência fluem em velocidade de linha diretamente no kernel OVS.
        """
        src_ip = ip_pkt.src
        dst_ip = ip_pkt.dst

        self._register_host(src_ip, eth_pkt.src, datapath.id, in_port)

        if dst_ip not in self.hosts:
            self.logger.debug(
                "[IPv4] Destino %s ainda desconhecido em self.hosts; aguardando ARP.",
                dst_ip
            )
            return

        dst_info = self.hosts[dst_ip]
        src_dpid = datapath.id
        dst_dpid = dst_info['dpid']

        # 1. Calcula e instala a rota de IDA (src_ip -> dst_ip)
        path_fwd = self.find_route(src_dpid, dst_dpid)
        if not path_fwd:
            return

        first_hop_port = self.install_path(
            path=path_fwd,
            src_ip=src_ip,
            dst_ip=dst_ip,
            dst_host_port=dst_info['port']
        )
        if first_hop_port is None:
            return

        # 2. Instala proativamente a rota de VOLTA (dst_ip -> src_ip) se o host origem
        #    estiver registrado, eliminando o atraso de Packet-In no pacote de resposta
        if src_ip in self.hosts:
            src_info = self.hosts[src_ip]
            path_rev = self.find_route(dst_dpid, src_info['dpid'])
            if path_rev:
                self.install_path(
                    path=path_rev,
                    src_ip=dst_ip,
                    dst_ip=src_ip,
                    dst_host_port=src_info['port']
                )

        # 3. Encaminha o pacote original que disparou o Packet-In (OFP_NO_BUFFER)
        self._send_packet_out(datapath, first_hop_port, raw_data, in_port=in_port)

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _packet_in_handler(self, ev):
        """
        Intercepta pacotes enviados pelos switches ao controlador via Packet-In:
          - LLDP (0x88CC): ignorado aqui (consumido pelo módulo ryu.topology.switches).
          - IPv6 (0x86DD): ignorado para evitar ruído de controle (NDP/mDNS).
          - ARP  (0x0806): tratado por _handle_arp() (descoberta + ARP Proxy sem loops).
          - IPv4 (0x0800): tratado por _handle_ipv4() (find_route + install_path + Packet-Out).

        Conceito Pedagógico (Porta de Entrada do Plano de Controle):
            É o "rádio de atendimento" do Gerente Geral (Ryu). Sempre que um switch
            recebe um pacote que casa na regra Table-Miss (prioridade 0) ou na regra de
            interceptação ARP (prioridade 10), ele encapsula o quadro Ethernet em uma
            mensagem OpenFlow OFPT_PACKET_IN e a entrega a este handler para decisão.
        """
        msg = ev.msg
        datapath = msg.datapath
        in_port = msg.match['in_port']

        pkt = packet.Packet(msg.data)
        eth_pkt = pkt.get_protocol(ethernet.ethernet)
        if eth_pkt is None:
            return

        # Ignora LLDP e IPv6
        if eth_pkt.ethertype in (ether_types.ETH_TYPE_LLDP, ether_types.ETH_TYPE_IPV6):
            return

        arp_pkt = pkt.get_protocol(arp.arp)
        if arp_pkt:
            self._handle_arp(datapath, in_port, arp_pkt, msg.data)
            return

        ip_pkt = pkt.get_protocol(ipv4.ipv4)
        if ip_pkt:
            self._handle_ipv4(datapath, in_port, eth_pkt, ip_pkt, msg.data)

    # =========================================================================
    # 7. Impressão Amigável e Consolidada da Topologia Completa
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
