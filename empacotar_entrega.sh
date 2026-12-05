#!/usr/bin/env bash
# ==============================================================================
# Trabalho SDN 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho
# Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
# Autores: Alan Saar e Leonardo Herkenhoff
#
# Script: empacotar_entrega.sh
# Objetivo:
#   1. Regenerar os gráficos e recompilar o relatório técnico em PDF.
#   2. Validar a presença de todos os códigos, testes, dados coletados,
#      gráficos e relatório final exigidos pela especificação.
#   3. Gerar o arquivo ZIP final para submissão no AVA / Moodle,
#      excluindo ambientes virtuais (.venv), devrefs, histórico git e caches.
# ==============================================================================

set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

ZIP_NAME="trab-sdn-02-alan-leonardo.zip"
ZIP_PATH="$PROJECT_ROOT/$ZIP_NAME"

echo "===================================================================="
echo "   Empacotador de Entrega — Trabalho SDN 02 (PPCOMP / IFES)        "
echo "===================================================================="

# 1. Recompila o relatório Typst para garantir que o PDF está atualizado
echo "[1/4] Recompilando o relatório técnico em PDF..."
./gerar_relatorio.sh > /dev/null

if [ ! -f "relatorio/relatorio.pdf" ]; then
    echo "[Erro] O arquivo relatorio/relatorio.pdf não foi gerado!"
    exit 1
fi
echo "      [✓] relatorio/relatorio.pdf atualizado com sucesso."

# 2. Validação dos artefatos obrigatórios da especificação
echo ""
echo "[2/4] Validando artefatos obrigatórios da entrega..."

REQUIRED_FILES=(
    "topo_discover.py"
    "fctmain.py"
    "plot_results.py"
    "export_topology_graph.py"
    "run_experiments.sh"
    "gerar_relatorio.sh"
    "empacotar_entrega.sh"
    "README.md"
    "tests/test_routing.py"
    "tests/test_forwarding.py"
    "tests/test_failover.py"
    "tests/test_fctmain.py"
    "tests/test_mininet_connectivity.py"
    "tests/executando_os_testes.md"
    "relatorio/img/topo_torus3x3_networkx.png"
    "relatorio/img/topo_spineleaf_networkx.png"
    "relatorio/img/fct_exp1_barras.png"
    "relatorio/img/throughput_torus_ospf_exp1.png"
    "relatorio/img/throughput_torus_ecmp_exp1.png"
    "relatorio/img/throughput_spineleaf_ospf_exp1.png"
    "relatorio/img/throughput_spineleaf_ecmp_exp1.png"
    "relatorio/img/throughput_torus_ospf_exp2.png"
    "relatorio/img/throughput_torus_ecmp_exp2.png"
    "relatorio/img/throughput_spineleaf_ospf_exp2.png"
    "relatorio/img/throughput_spineleaf_ecmp_exp2.png"
    "relatorio/relatorio.typ"
    "relatorio/relatorio.pdf"
)

for file in "${REQUIRED_FILES[@]}"; do
    if [ ! -f "$file" ]; then
        echo "      [X] Arquivo obrigatório ausente: $file"
        exit 1
    else
        echo "      [✓] $file"
    fi
done

# 3. Remoção de pacote anterior se existente
echo ""
echo "[3/4] Criando arquivo ZIP da entrega ($ZIP_NAME)..."
rm -f "$ZIP_PATH"

# 4. Compactação seletiva (excluindo .venv, devrefs, .git, caches e temporários)
zip -r "$ZIP_PATH" \
    topo_discover.py \
    fctmain.py \
    plot_results.py \
    export_topology_graph.py \
    run_experiments.sh \
    gerar_relatorio.sh \
    empacotar_entrega.sh \
    README.md \
    tests/ \
    resultados/ \
    relatorio/ \
    -x "*.venv*" \
    -x "*__pycache__*" \
    -x "*.git*" \
    -x "*.pyc" \
    -x "*.DS_Store" > /dev/null

echo "      [✓] Arquivo ZIP compactado com sucesso!"

# 5. Resumo da Entrega
ZIP_SIZE=$(du -h "$ZIP_PATH" | awk '{print $1}')
PDF_SIZE=$(du -h "relatorio/relatorio.pdf" | awk '{print $1}')

echo ""
echo "===================================================================="
echo "   PACOTE DE ENTREGA PRONTO PARA O AVA / MOODLE                   "
echo "===================================================================="
echo "1. Pacote ZIP:        $ZIP_PATH ($ZIP_SIZE)"
echo "2. Relatório Técnico: relatorio/relatorio.pdf ($PDF_SIZE)"
echo "===================================================================="
echo "Para atualizar o pacote após qualquer edição, execute novamente:"
echo "    ./empacotar_entrega.sh"
echo "===================================================================="
