#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trabalho SDN 02 — Geração de Gráficos Científicos (Matplotlib 300 DPI)
Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
Autores: Alan Saar e Leonardo Herkenhoff

Módulo: plot_results.py
Objetivo:
    Ler os artefatos coletados em `resultados/` (`bwm_*.csv` e `summary_*.json`)
    e gerar gráficos em padrão acadêmico (PNG 300 DPI) em `relatorio/img/`:
      1. 8 Gráficos de Linha ("Vazão vs. Tempo"), com TODOS os switches da topologia
         plotados simultaneamente no mesmo gráfico (4 do Exp. 1 + 4 do Exp. 2).
         - Nos gráficos do Experimento 2, marca-se com linha vertical vermelha e
           anotação o instante exato da queda do enlace (`fail_elapsed_s`),
           evidenciando a queda e a subsequente curva de convergência/recuperação.
      2. 1 Gráfico de Barras comparando o Flow Completion Time (FCT) total das
         4 combinações de topologia/roteamento do Experimento 1, destacando o
         ganho percentual do ECMP sobre o OSPF.

Conceito Pedagógico (Agregação de Vazão por Switch a partir do bwm-ng):
    Cada linha do CSV gerado por `bwm-ng -o csv -u bits -T rate -t 500 -a 2`
    traz a taxa instantânea de uma interface virtual do switch (`sX-ethY`), com:
      - coluna 0: timestamp Unix (segundos)
      - coluna 1: nome da interface (`s1-eth1`, `s3-eth2`, ...)
      - coluna 16: bits_out/s (TX)
    Como todo pacote comutado por um switch entra por uma porta e sai por outra,
    somar `bits_out/s` de todas as portas pertencentes a um switch `sX` (excluindo
    `lo`) em cada janela de 0,5 s fornece exatamente a vazão encaminhada (Mbps)
    por aquele switch sem contagem dupla!

Execução:
    uv run --with matplotlib python3 plot_results.py
"""

import argparse
import csv
import json
import os
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


# Paleta distinta de alto contraste (amigável a daltonismo) para até 9 switches
SWITCH_COLORS = {
    "s1": "#1B4F72",  # Azul escuro (Spine 1 destaque)
    "s2": "#E67E22",  # Laranja vivo (Spine 2 destaque)
    "s3": "#27AE60",  # Verde
    "s4": "#C0392B",  # Vermelho (nó da falha no Torus)
    "s5": "#8E44AD",  # Roxo (nó da falha no Torus)
    "s6": "#16A085",  # Turquesa (nó do desvio em anel no Torus)
    "s7": "#D4AC0D",  # Amarelo ocre
    "s8": "#5D6D7E",  # Cinza ardósia
    "s9": "#D35400",  # Laranja queimado
}


def setup_academic_style():
    """Configura estilo limpo de publicação acadêmica no Matplotlib."""
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans", "Liberation Sans", "Arial"],
        "font.size": 10,
        "axes.titlesize": 12.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 11,
        "axes.labelweight": "bold",
        "axes.edgecolor": "#4A5568",
        "axes.linewidth": 0.9,
        "grid.color": "#CBD5E0",
        "grid.linestyle": "--",
        "grid.alpha": 0.7,
        "legend.frameon": True,
        "legend.facecolor": "#F8FAFC",
        "legend.edgecolor": "#CBD5E0",
        "figure.facecolor": "white",
    })


def load_switch_throughput_series(summary_data, results_dir):
    """
    Lê o CSV do `bwm-ng` associado ao cenário e agrega a vazão encaminhada
    (soma de `bits_out/s` em Mbps sobre todas as interfaces de cada switch)
    em intervalos regulares de 0,5 s relativos ao início do estresse Iperf (t = 0).
    """
    bwm_csv = summary_data["bwm_csv"]
    if not os.path.exists(bwm_csv):
        bwm_csv = os.path.join(results_dir, os.path.basename(bwm_csv))

    t0 = summary_data["start_unix_ts"]
    sw_ifaces = summary_data["switch_interfaces"]
    iface_to_sw = {ifc: sw for sw, ifcs in sw_ifaces.items() for ifc in ifcs}
    switches = sorted(sw_ifaces.keys(), key=lambda x: int(x[1:]))

    buckets = defaultdict(lambda: defaultdict(float))

    with open(bwm_csv, "r", encoding="utf-8") as cf:
        for row in csv.reader(cf):
            if len(row) < 19:
                continue
            sw = iface_to_sw.get(row[1])
            if not sw:
                continue
            t_rel = float(row[0]) - t0
            # Ignora margem muito anterior ao início ou muito posterior ao término
            if t_rel < -1.5:
                continue
            bin_t = round(t_rel * 2.0) / 2.0  # resolução de 0,5 s
            mbps_out = float(row[16]) / 1e6
            buckets[bin_t][sw] += mbps_out

    times = sorted(buckets.keys())
    series = {sw: [buckets[t].get(sw, 0.0) for t in times] for sw in switches}
    return times, switches, series


def plot_throughput_scenario(summary_path, results_dir, img_dir):
    """
    Gera o gráfico de linha "Vazão vs. Tempo" com TODOS os switches plotados
    simultaneamente para um cenário específico.
    """
    with open(summary_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    times, switches, series = load_switch_throughput_series(data, results_dir)
    scenario = data["scenario"]
    topo = data["topology"]
    routing = data["routing"].upper()
    exp = data["exp"]
    fct = data["stats"]["fct_seconds"]

    topo_label = "Torus 3×3 (Malha 2D)" if topo == "torus" else "Spine-Leaf (2 Spines × 6 Leafs)"
    exp_label = "Exp. 1 — FCT Clássico" if exp == 1 else "Exp. 2 — Reação a Falhas"

    fig, ax = plt.subplots(figsize=(10.5, 5.4), dpi=300)

    for sw in switches:
        color = SWITCH_COLORS.get(sw, "#2C3E50")
        # Destaca visualmente os Spines (s1, s2) no Spine-Leaf e os nós da falha/desvio no Torus
        if topo == "spineleaf" and sw in ("s1", "s2"):
            lw = 2.6
            alpha = 0.98
            label = f"{sw} (Spine)"
            zorder = 4
        elif topo == "spineleaf":
            lw = 1.4
            alpha = 0.78
            label = f"{sw} (Leaf)"
            zorder = 2
        elif exp == 2 and sw in ("s4", "s5", "s6"):
            lw = 2.3
            alpha = 0.95
            suffix = " (anel)" if sw == "s6" else " (falha)"
            label = f"{sw}{suffix}"
            zorder = 4
        else:
            lw = 1.6
            alpha = 0.82
            label = sw
            zorder = 2

        ax.plot(times, series[sw], label=label, color=color, linewidth=lw, alpha=alpha, zorder=zorder)

    # Marca o instante de conclusão total (FCT)
    ax.axvline(
        x=fct,
        color="#2D3748",
        linestyle=":",
        linewidth=1.5,
        alpha=0.85,
        label=f"FCT total ({fct:.2f} s)",
    )

    # No Experimento 2, destaca o momento exato da queda física do enlace
    if exp == 2 and data.get("fail_injected") and data.get("fail_elapsed_s") is not None:
        t_fail = data["fail_elapsed_s"]
        sw_a, sw_b = data["fail_link"]
        ax.axvline(
            x=t_fail,
            color="#C0392B",
            linestyle="--",
            linewidth=2.2,
            zorder=5,
            label=f"Falha {sw_a}↔{sw_b} (t={t_fail:.2f} s)",
        )
        ymax = ax.get_ylim()[1]
        ax.annotate(
            f"Queda {sw_a} ↔ {sw_b}\n(t = {t_fail:.2f} s)",
            xy=(t_fail, ymax * 0.92),
            xytext=(t_fail + max(1.8, fct * 0.05), ymax * 0.87),
            fontsize=9,
            fontweight="bold",
            color="#922B21",
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#FDEDEC", edgecolor="#C0392B", lw=1.1),
            arrowprops=dict(arrowstyle="->", color="#C0392B", lw=1.4),
            zorder=6,
        )

    ax.set_title(
        f"Vazão por Switch ao Longo do Tempo — {topo_label} | {routing} | {exp_label}",
        pad=12,
        color="#1A365D",
    )
    ax.set_xlabel("Tempo decorrido desde o início do estresse Iperf (s)")
    ax.set_ylabel("Vazão encaminhada por switch (Mbps)")
    ax.set_xlim(left=-1.0, right=max(times) + 0.5)
    ax.set_ylim(bottom=0.0)
    ax.grid(True)

    # Legenda fora do gráfico à direita para não encobrir nenhuma curva
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1.0), fontsize=8.8)

    out_path = os.path.join(img_dir, f"throughput_{scenario}.png")
    os.makedirs(img_dir, exist_ok=True)
    fig.tight_layout()
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"[Plot] Gráfico de linha gerado: {out_path}")
    return out_path


def plot_fct_exp1_bar_chart(results_dir, img_dir):
    """
    Gera o gráfico de barras obrigatório do Experimento 1 contrastando o
    Flow Completion Time (FCT) final das 4 combinações de topologia/roteamento.
    """
    order = [
        ("torus_ospf_exp1", "Torus 3×3\nOSPF", "#2E86C1"),
        ("torus_ecmp_exp1", "Torus 3×3\nECMP", "#1ABC9C"),
        ("spineleaf_ospf_exp1", "Spine-Leaf\nOSPF", "#D35400"),
        ("spineleaf_ecmp_exp1", "Spine-Leaf\nECMP", "#27AE60"),
    ]

    labels = []
    fct_totals = []
    fct_avgs = []
    colors = []

    for scenario, label, color in order:
        spath = os.path.join(results_dir, f"summary_{scenario}.json")
        with open(spath, "r", encoding="utf-8") as f:
            d = json.load(f)
        labels.append(label)
        fct_totals.append(d["stats"]["fct_seconds"])
        fct_avgs.append(d["stats"]["avg_flow_fct_seconds"])
        colors.append(color)

    fig, ax = plt.subplots(figsize=(9.2, 5.4), dpi=300)
    x = list(range(len(labels)))
    bars = ax.bar(x, fct_totals, width=0.56, color=colors, edgecolor="#1A202C", linewidth=1.1, zorder=3)

    # Rótulos numéricos exatos no topo de cada barra
    for bar, val, avg in zip(bars, fct_totals, fct_avgs):
        ax.text(
            bar.get_x() + bar.get_width() / 2.0,
            val + 1.4,
            f"{val:.2f} s\n(média: {avg:.1f} s)",
            ha="center",
            va="bottom",
            fontsize=9.2,
            fontweight="bold",
            color="#1A202C",
        )

    # Anotações de redução percentual do ECMP em relação ao OSPF
    torus_gain = (1.0 - fct_totals[1] / fct_totals[0]) * 100.0
    spine_gain = (1.0 - fct_totals[3] / fct_totals[2]) * 100.0

    ax.annotate(
        f"ECMP: -{torus_gain:.1f}% no FCT",
        xy=(1, fct_totals[1] + 7.5),
        xytext=(0.5, max(fct_totals[0], fct_totals[1]) + 11.5),
        ha="center",
        fontsize=9.2,
        fontweight="bold",
        color="#0E6251",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#E8F8F5", edgecolor="#1ABC9C", lw=1.1),
        arrowprops=dict(arrowstyle="->", color="#1ABC9C", lw=1.3),
    )
    ax.annotate(
        f"ECMP: -{spine_gain:.1f}% no FCT",
        xy=(3, fct_totals[3] + 7.5),
        xytext=(2.5, max(fct_totals[2], fct_totals[3]) + 11.5),
        ha="center",
        fontsize=9.2,
        fontweight="bold",
        color="#145A32",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#EAFAF1", edgecolor="#27AE60", lw=1.1),
        arrowprops=dict(arrowstyle="->", color="#27AE60", lw=1.3),
    )

    ax.set_title(
        "Experimento 1 — Tempo Total de Conclusão de Fluxos (FCT): OSPF vs. ECMP",
        pad=14,
        color="#1A365D",
    )
    ax.set_ylabel("Flow Completion Time — FCT Total (segundos)")
    ax.set_xlabel("Combinação Topologia / Algoritmo de Roteamento (blocos de 5 MB all-to-all)")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=10.5, fontweight="bold")
    ax.set_ylim(0, max(fct_totals) * 1.28)
    ax.grid(axis="y", zorder=0)

    out_path = os.path.join(img_dir, "fct_exp1_barras.png")
    os.makedirs(img_dir, exist_ok=True)
    fig.tight_layout()
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"[Plot] Gráfico de barras FCT gerado: {out_path}")
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Gera os gráficos acadêmicos do Trabalho SDN 02.")
    parser.add_argument("--results-dir", default="resultados", help="Diretório com bwm_*.csv e summary_*.json")
    parser.add_argument("--img-dir", default="relatorio/img", help="Diretório de saída dos PNGs (300 DPI)")
    args = parser.parse_args()

    setup_academic_style()

    scenarios = [
        "torus_ospf_exp1",
        "torus_ecmp_exp1",
        "spineleaf_ospf_exp1",
        "spineleaf_ecmp_exp1",
        "torus_ospf_exp2",
        "torus_ecmp_exp2",
        "spineleaf_ospf_exp2",
        "spineleaf_ecmp_exp2",
    ]

    for sc in scenarios:
        spath = os.path.join(args.results_dir, f"summary_{sc}.json")
        if not os.path.exists(spath):
            raise FileNotFoundError(f"Resumo não encontrado: {spath}")
        plot_throughput_scenario(spath, args.results_dir, args.img_dir)

    plot_fct_exp1_bar_chart(args.results_dir, args.img_dir)
    print("[✓] Todos os 9 gráficos acadêmicos foram gerados com sucesso em", args.img_dir)


if __name__ == "__main__":
    main()
