#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Exportador de Diagramas das Topologias Fixas (NetworkX + Matplotlib)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Script: export_topology_graph.py
Objetivo:
    Renderizar em alta resolução (300 DPI) os diagramas das duas topologias
    oficiais do Trabalho 02 (Malha 2D Torus 3x3 e Spine-Leaf 2x6) destacando:
      - Switches de núcleo/borda (OVS OpenFlow 1.3),
      - Hosts acoplados com seus IPs determinísticos,
      - Enlaces físicos regulares (5 Mbps) e o enlace derrubado no Experimento 2
        (`s4 <-> s5` no Torus 3x3; `s3 <-> s1` no Spine-Leaf).

Execução:
    uv run --with networkx --with matplotlib python3 export_topology_graph.py --all
"""

import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import networkx as nx

from fctmain import get_topology_spec


def render_torus_3x3(output_path):
    """Renderiza a topologia Malha 2D (Torus 3x3) com anéis horizontais/verticais em arco."""
    spec = get_topology_spec("torus")
    G = nx.Graph()
    G.add_nodes_from(spec["switches"])
    G.add_edges_from(spec["inter_switch_links"])

    # Coordenadas em grade 3x3
    pos = {
        "s1": (0.0, 2.0), "s2": (2.0, 2.0), "s3": (4.0, 2.0),
        "s4": (0.0, 1.0), "s5": (2.0, 1.0), "s6": (4.0, 1.0),
        "s7": (0.0, 0.0), "s8": (2.0, 0.0), "s9": (4.0, 0.0),
    }

    fig, ax = plt.subplots(figsize=(8.6, 6.4), dpi=300)
    ax.set_title(
        "Topologia 1 — Malha 2D (Torus 3×3): 9 Switches, 18 Enlaces Físicos (Grau 4)",
        fontsize=12.5,
        fontweight="bold",
        pad=16,
        color="#1A365D",
    )

    fail_edge = frozenset(spec["fail_link"])
    wrap_edges = {
        frozenset(("s1", "s3")), frozenset(("s4", "s6")), frozenset(("s7", "s9")),
        frozenset(("s1", "s7")), frozenset(("s2", "s8")), frozenset(("s3", "s9")),
    }

    # 1. Enlaces internos da grade (retos)
    grid_edges = [
        (u, v) for u, v in G.edges()
        if frozenset((u, v)) not in wrap_edges and frozenset((u, v)) != fail_edge
    ]
    nx.draw_networkx_edges(
        G, pos, edgelist=grid_edges, ax=ax,
        width=2.6, edge_color="#2B6CB0",
    )

    # 2. Enlace de falha do Experimento 2 (s4 <-> s5) em vermelho tracejado
    nx.draw_networkx_edges(
        G, pos, edgelist=[spec["fail_link"]], ax=ax,
        width=3.2, edge_color="#C0392B", style="dashed",
    )

    # 3. Enlaces de fechamento em anel (curvos para legibilidade)
    h_wrap = [("s1", "s3"), ("s4", "s6"), ("s7", "s9")]
    v_wrap = [("s1", "s7"), ("s2", "s8"), ("s3", "s9")]

    for idx, (u, v) in enumerate(h_wrap):
        rad = -0.34 if idx == 0 else (0.34 if idx == 2 else 0.28)
        nx.draw_networkx_edges(
            G, pos, edgelist=[(u, v)], ax=ax,
            arrows=True, arrowstyle="-",
            width=2.0, edge_color="#16A085", style="solid", alpha=0.85,
            connectionstyle=f"arc3,rad={rad}",
        )
    for idx, (u, v) in enumerate(v_wrap):
        rad = 0.34 if idx == 0 else (-0.34 if idx == 2 else -0.26)
        nx.draw_networkx_edges(
            G, pos, edgelist=[(u, v)], ax=ax,
            arrows=True, arrowstyle="-",
            width=2.0, edge_color="#16A085", style="solid", alpha=0.85,
            connectionstyle=f"arc3,rad={rad}",
        )

    # 4. Switches (quadrados azuis)
    nx.draw_networkx_nodes(
        G, pos, nodelist=spec["switches"], ax=ax,
        node_shape="s", node_size=1650, node_color="#2E86C1",
        edgecolors="#1A365D", linewidths=2.2,
    )

    labels = {f"s{i}": f"s{i}\n(h{i})" for i in range(1, 10)}
    nx.draw_networkx_labels(
        G, pos, labels=labels, ax=ax,
        font_size=9.5, font_weight="bold", font_color="white",
    )

    ax.text(
        1.0, 1.07, "FALHA\nExp. 2", ha="center", va="bottom",
        fontsize=8.5, fontweight="bold", color="#922B21",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="#FDEDEC", edgecolor="#C0392B"),
    )

    legend_handles = [
        Line2D([0], [0], color="#2B6CB0", lw=2.6, label="Enlaces regulares da grade (5 Mbps)"),
        Line2D([0], [0], color="#16A085", lw=2.2, label="Fechamento em anel — Torus (5 Mbps)"),
        Line2D([0], [0], color="#C0392B", lw=3.0, ls="--", label="Enlace derrubado no Exp. 2 (s4 ↔ s5)"),
        Line2D([0], [0], marker="s", color="w", markerfacecolor="#2E86C1",
               markeredgecolor="#1A365D", markersize=10, label="Switch OVS (OF 1.3) + Host h1..h9 (20 Mbps)"),
    ]
    ax.legend(handles=legend_handles, loc="lower center", bbox_to_anchor=(0.5, -0.15), ncol=2, frameon=True, fontsize=8.8)
    ax.set_xlim(-0.85, 4.85)
    ax.set_ylim(-0.65, 2.75)
    ax.axis("off")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    fig.tight_layout()
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"[Topology] Diagrama Torus 3x3 salvo em: {output_path}")


def render_spine_leaf(output_path):
    """Renderiza a topologia Spine-Leaf (2 Spines x 6 Leafs + 6 Hosts)."""
    spec = get_topology_spec("spineleaf")
    G = nx.Graph()
    G.add_nodes_from(spec["switches"])
    G.add_edges_from(spec["inter_switch_links"])

    spines = ["s1", "s2"]
    leafs = ["s3", "s4", "s5", "s6", "s7", "s8"]
    hosts = [h for h, _, _, _ in spec["hosts"]]

    for h, sw, _, _ in spec["hosts"]:
        G.add_node(h)
        G.add_edge(h, sw)

    pos = {
        "s1": (1.5, 2.2),
        "s2": (3.5, 2.2),
    }
    for idx, lf in enumerate(leafs):
        pos[lf] = (float(idx), 1.0)
        pos[f"h{idx + 3}"] = (float(idx), 0.0)

    fig, ax = plt.subplots(figsize=(9.6, 5.8), dpi=300)
    ax.set_title(
        "Topologia 2 — Spine-Leaf (Datacenter): 2 Spines × 6 Leafs (12 Enlaces Inter-Switch)",
        fontsize=12.5,
        fontweight="bold",
        pad=14,
        color="#1A365D",
    )

    fail_edge = frozenset(spec["fail_link"])
    normal_fabric = [
        (u, v) for u, v in spec["inter_switch_links"]
        if frozenset((u, v)) != fail_edge
    ]
    host_edges = [(h, sw) for h, sw, _, _ in spec["hosts"]]

    nx.draw_networkx_edges(
        G, pos, edgelist=normal_fabric, ax=ax,
        width=2.3, edge_color="#2B6CB0", alpha=0.88,
    )
    nx.draw_networkx_edges(
        G, pos, edgelist=[spec["fail_link"]], ax=ax,
        width=3.2, edge_color="#C0392B", style="dashed",
    )
    nx.draw_networkx_edges(
        G, pos, edgelist=host_edges, ax=ax,
        width=1.8, edge_color="#718096", style="dotted",
    )

    nx.draw_networkx_nodes(
        G, pos, nodelist=spines, ax=ax,
        node_shape="s", node_size=1950, node_color="#1B4F72",
        edgecolors="#0B2545", linewidths=2.4,
    )
    nx.draw_networkx_nodes(
        G, pos, nodelist=leafs, ax=ax,
        node_shape="s", node_size=1550, node_color="#2E86C1",
        edgecolors="#1A365D", linewidths=2.0,
    )
    nx.draw_networkx_nodes(
        G, pos, nodelist=hosts, ax=ax,
        node_shape="o", node_size=1750, node_color="#27AE60",
        edgecolors="#145A32", linewidths=1.8,
    )

    sw_labels = {sp: f"{sp}\n(Spine)" for sp in spines}
    sw_labels.update({lf: f"{lf}\n(Leaf)" for lf in leafs})
    host_labels = {h: f"{h}\n{ip_cidr.split('/')[0]}" for h, _, ip_cidr, _ in spec["hosts"]}

    nx.draw_networkx_labels(
        G, pos, labels=sw_labels, ax=ax,
        font_size=8.8, font_weight="bold", font_color="white",
    )
    nx.draw_networkx_labels(
        G, pos, labels=host_labels, ax=ax,
        font_size=7.4, font_weight="bold", font_color="white",
    )

    ax.annotate(
        "Falha Exp. 2\n(s3 ↔ s1)",
        xy=(0.75, 1.6),
        xytext=(-0.35, 1.85),
        fontsize=8.8,
        fontweight="bold",
        color="#922B21",
        bbox=dict(boxstyle="round,pad=0.3", facecolor="#FDEDEC", edgecolor="#C0392B"),
        arrowprops=dict(arrowstyle="->", color="#C0392B", lw=1.4),
    )

    legend_handles = [
        Line2D([0], [0], color="#2B6CB0", lw=2.4, label="Enlaces Spine ↔ Leaf (5 Mbps)"),
        Line2D([0], [0], color="#C0392B", lw=3.0, ls="--", label="Enlace derrubado no Exp. 2 (s3 ↔ s1)"),
        Line2D([0], [0], color="#718096", lw=2.0, ls=":", label="Acesso Host ↔ Leaf (20 Mbps)"),
        Line2D([0], [0], marker="s", color="w", markerfacecolor="#1B4F72",
               markeredgecolor="#0B2545", markersize=10, label="Switches Spine (núcleo: s1, s2)"),
        Line2D([0], [0], marker="s", color="w", markerfacecolor="#2E86C1",
               markeredgecolor="#1A365D", markersize=10, label="Switches Leaf (borda: s3..s8)"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#27AE60",
               markeredgecolor="#145A32", markersize=10, label="Hosts finais (h3..h8)"),
    ]
    ax.legend(handles=legend_handles, loc="lower center", bbox_to_anchor=(0.5, -0.18), ncol=3, frameon=True, fontsize=8.4)
    ax.set_xlim(-0.7, 5.7)
    ax.set_ylim(-0.55, 2.75)
    ax.axis("off")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    fig.tight_layout()
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"[Topology] Diagrama Spine-Leaf salvo em: {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Exporta diagramas NetworkX das topologias do Trabalho 02.")
    parser.add_argument("--all", action="store_true", help="Gera os diagramas Torus 3x3 e Spine-Leaf")
    parser.add_argument("--img-dir", default="relatorio/img", help="Diretório de saída dos PNGs")
    args = parser.parse_args()

    render_torus_3x3(os.path.join(args.img_dir, "topo_torus3x3_networkx.png"))
    render_spine_leaf(os.path.join(args.img_dir, "topo_spineleaf_networkx.png"))


if __name__ == "__main__":
    main()
