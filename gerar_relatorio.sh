#!/usr/bin/env bash
# ==============================================================================
# Trabalho SDN 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho
# Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
# Autores: Alan Saar e Leonardo Herkenhoff
#
# Script: gerar_relatorio.sh
# Objetivo:
#   1. Garantir que os diagramas de topologia e os 9 gráficos acadêmicos estejam
#      gerados em `relatorio/img/` (300 DPI).
#   2. Compilar o relatório técnico em Typst (`relatorio/relatorio.typ`) para PDF.
#
# Uso:
#   ./gerar_relatorio.sh          # Compilação única
#   ./gerar_relatorio.sh --watch  # Modo contínuo (recompila ao salvar)
# ==============================================================================

set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

RELATORIO_DIR="$PROJECT_ROOT/relatorio"
SRC_TYP="$RELATORIO_DIR/relatorio.typ"
OUT_PDF="$RELATORIO_DIR/relatorio.pdf"

if ! command -v typst &> /dev/null; then
    echo "[Erro] O compilador Typst não foi encontrado no PATH."
    echo "       Instale no Arch Linux com: sudo pacman -S typst"
    exit 1
fi

echo "===================================================================="
echo "   Compilador do Relatório Técnico Typst — Trabalho SDN 02 (IFES)  "
echo "===================================================================="
echo "[*] Fonte:   $SRC_TYP"
echo "[*] Destino: $OUT_PDF"

# Garante que os diagramas das topologias estejam gerados
if [ ! -f "$RELATORIO_DIR/img/topo_torus3x3_networkx.png" ] || [ ! -f "$RELATORIO_DIR/img/topo_spineleaf_networkx.png" ]; then
    echo "[*] Diagramas de topologia ausentes. Gerando via export_topology_graph.py..."
    uv run --with networkx --with matplotlib python3 export_topology_graph.py --all
fi

# Garante que os gráficos dos experimentos estejam gerados
if [ ! -f "$RELATORIO_DIR/img/fct_exp1_barras.png" ] || [ ! -f "$RELATORIO_DIR/img/throughput_spineleaf_ecmp_exp2.png" ]; then
    echo "[*] Gráficos experimentais ausentes. Gerando via plot_results.py..."
    uv run --with matplotlib python3 plot_results.py
fi

if [ "${1:-}" == "--watch" ]; then
    echo ""
    echo "[*] Modo de observação contínua (--watch) ativado."
    echo "    Pressione Ctrl+C para encerrar."
    typst watch "$SRC_TYP" "$OUT_PDF"
else
    typst compile "$SRC_TYP" "$OUT_PDF"
    echo ""
    echo "[✓] Relatório compilado com sucesso!"

    if command -v pdfinfo &> /dev/null; then
        PAGES=$(pdfinfo "$OUT_PDF" | grep "Pages:" | awk '{print $2}')
        SIZE=$(du -h "$OUT_PDF" | awk '{print $1}')
        echo "    - Tamanho: $SIZE"
        echo "    - Páginas: $PAGES páginas"
    fi
    echo "    - Arquivo: $OUT_PDF"
fi
