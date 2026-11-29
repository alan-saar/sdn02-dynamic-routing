#!/usr/bin/env bash
# ==============================================================================
# Trabalho SDN 02 — Roteamento Dinâmico, Tolerância a Falhas e Análise de Desempenho
# Programa de Pós-Graduação em Informática (PPCOMP) — IFES Campus Serra
# Autores: Alan Saar e Leonardo Herkenhoff
#
# Script: run_experiments.sh
# Objetivo:
#   Orquestrar e automatizar a execução das 8 rodadas experimentais oficiais:
#     2 topologias (torus, spineleaf) x 2 roteamentos (ospf, ecmp) x 2 experimentos (1, 2)
#   utilizando o script único `fctmain.py` e coletando os CSVs do `bwm-ng`,
#   os resumos JSON de FCT e os logs do Ryu em `resultados/`.
#
# Uso:
#   ./run_experiments.sh          # Executa as 8 rodadas oficiais (bloco 5M, falha em 12s)
#   ./run_experiments.sh --smoke  # Validação rápida das 8 rodadas (bloco 1M, falha em 3s -> /tmp/smoke_sdn)
# ==============================================================================

set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

RYU_BIN="$PROJECT_ROOT/.venv-ryu/bin/ryu-manager"
SMOKE_MODE=false
OUTPUT_DIR="$PROJECT_ROOT/resultados"
EXTRA_ARGS=()

if [ "${1:-}" = "--smoke" ]; then
    SMOKE_MODE=true
    OUTPUT_DIR="/tmp/smoke_sdn"
    EXTRA_ARGS=(--size 1M --fail-time 3 --output-dir "$OUTPUT_DIR")
fi

mkdir -p "$OUTPUT_DIR"

echo "=========================================================================="
if [ "$SMOKE_MODE" = true ]; then
    echo "   BATERIA DE SMOKE TEST SDN 02 (8 cenários | 1M | falha 3s)              "
else
    echo "   BATERIA OFICIAL DE EXPERIMENTOS SDN 02 (8 cenários | 5M | falha 12s)   "
fi
echo "   Diretório de saída: $OUTPUT_DIR"
echo "=========================================================================="

# 1. Verifica ambiente virtual do Ryu (.venv-ryu) com NetworkX
if [ ! -f "$RYU_BIN" ]; then
    echo "[!] Ambiente virtual do Ryu não encontrado em .venv-ryu."
    echo "    Criando ambiente virtual com uv (Python 3.9 + Ryu 4.34 + NetworkX)..."
    uv venv --python 3.9 .venv-ryu
    uv pip install --python .venv-ryu/bin/python "setuptools<58" wheel
    uv pip install --python .venv-ryu/bin/python --no-build-isolation \
        "eventlet==0.30.2" "dnspython<2.0.0" "ryu==4.34" networkx
fi

# 2. Verifica ferramentas obrigatórias (iperf e bwm-ng)
for cmd in iperf bwm-ng ovs-vsctl; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "[Erro] Ferramenta obrigatória não encontrada no PATH: $cmd"
        echo "       Instale no Arch Linux com: sudo pacman -S iperf bwm-ng openvswitch"
        exit 1
    fi
done

# 3. Garante que os serviços do Open vSwitch estejam ativos
echo "[*] Verificando serviços do Open vSwitch..."
if ! sudo ovs-vsctl show >/dev/null 2>&1; then
    echo "[*] Iniciando ovsdb-server e ovs-vswitchd..."
    sudo systemctl start ovsdb-server ovs-vswitchd
fi

# 4. Executa sequencialmente os 8 cenários (2 topologias x 2 roteamentos x 2 experimentos)
SCENARIOS=(
    "torus ospf 1"
    "torus ecmp 1"
    "spineleaf ospf 1"
    "spineleaf ecmp 1"
    "torus ospf 2"
    "torus ecmp 2"
    "spineleaf ospf 2"
    "spineleaf ecmp 2"
)

TOTAL=${#SCENARIOS[@]}
IDX=0

for entry in "${SCENARIOS[@]}"; do
    IDX=$((IDX + 1))
    read -r TOPO ROUTING EXP <<< "$entry"

    echo ""
    echo "=========================================================================="
    echo "   [$IDX/$TOTAL] Topologia: $TOPO | Roteamento: $ROUTING | Experimento: $EXP"
    echo "=========================================================================="

    sudo python3 -u fctmain.py \
        --topology "$TOPO" \
        --routing "$ROUTING" \
        --exp "$EXP" \
        "${EXTRA_ARGS[@]}"

    # Pausa curta entre rodadas para acomodação de sockets/interfaces no kernel
    sleep 2
done

# 5. Tabela consolidada final a partir dos JSONs gerados
echo ""
echo "=========================================================================="
echo "   RESUMO CONSOLIDADO DAS 8 EXECUÇÕES ($OUTPUT_DIR)"
echo "=========================================================================="
python3 - "$OUTPUT_DIR" <<'PYEOF'
import glob, json, os, sys

out_dir = sys.argv[1]
files = sorted(glob.glob(os.path.join(out_dir, "summary_*.json")))
print(f"{'Cenário':<24} {'Fluxos':<10} {'FCT Total (s)':<15} {'FCT Médio (s)':<15} {'Falha (s)':<10}")
print("-" * 76)
for path in files:
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    st = d["stats"]
    flows = f"{st['completed_flows']}/{st['total_flows']}"
    fail_s = f"{d['fail_elapsed_s']:.2f}" if d.get("fail_injected") else "-"
    avg_s = f"{st['avg_flow_fct_seconds']:.3f}" if st.get("avg_flow_fct_seconds") is not None else "-"
    print(f"{d['scenario']:<24} {flows:<10} {st['fct_seconds']:<15.3f} {avg_s:<15} {fail_s:<10}")
PYEOF
echo "=========================================================================="
echo "[✓] Todas as 8 execuções foram concluídas com sucesso!"
