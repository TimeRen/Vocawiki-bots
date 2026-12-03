#!/bin/bash
# 《周刊UTAU排行榜》纯后处理：把本机 create-tool 产出的 chart cache 过一遍
# 「曲名清洗 → 权重求解 → 整页表校验 → 收尾审计」，输出修正后的行与报告。
#
#   toolforge jobs run utau-chart --image python3.13 --wait \
#     --command "./Vocawiki-bots/deploy/toolforge/run-utau-chart.sh"
#
# 输入：${UTAU_CHART_IN:-$HOME/utau_chart/in} 目录下的每个 *.json
#       （create-tool 的 chart cache 形态 {"rows": [...]}，或裸行数组）。
# 输出：${UTAU_CHART_OUT:-$HOME/utau_chart/out}/<名>.fixed.json   修正后的行
#       ${UTAU_CHART_OUT:-$HOME/utau_chart/out}/<名>.report.json  机器可读报告
#
# 这一层**不联网、不下载视频、不做 OCR / AI**（那些是 phase 2），所以 job 不需要
# 任何网络权限，也不吃 AI key。计分规则可用 UTAU_CHART_RULE 覆盖（默认 2008）。
set -euo pipefail

# job 的工作目录是工具 home，不是仓库目录；脚本按自身位置定位仓库根。
REPO_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_DIR"

IN_DIR="${UTAU_CHART_IN:-$HOME/utau_chart/in}"
OUT_DIR="${UTAU_CHART_OUT:-$HOME/utau_chart/out}"
RULE="${UTAU_CHART_RULE:-2008}"

# 优先用 Toolforge 上共享的 venv；没有就退系统 python3（纯后处理只用 stdlib）。
PYTHON="$HOME/pyvenv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
    PYTHON="$(command -v python3 || true)"
fi
if [[ -z "$PYTHON" ]]; then
    echo "找不到 python3（也没有 $HOME/pyvenv/bin/python）" >&2
    exit 1
fi

if [[ ! -d "$IN_DIR" ]]; then
    echo "输入目录不存在：$IN_DIR" >&2
    echo "先把本机的 chart cache 传到工具 home 的 utau_chart/in/（或用 UTAU_CHART_IN 指定）" >&2
    exit 1
fi
mkdir -p "$OUT_DIR"

shopt -s nullglob
files=("$IN_DIR"/*.json)
shopt -u nullglob

if [[ ${#files[@]} -eq 0 ]]; then
    echo "输入目录里没有 *.json：$IN_DIR"
    exit 0
fi

count=0
for file in "${files[@]}"; do
    name="$(basename "$file" .json)"
    fixed="$OUT_DIR/$name.fixed.json"
    report="$OUT_DIR/$name.report.json"
    echo "处理 $name …"
    "$PYTHON" -m bots.utau_chart \
        --input "$file" \
        --out "$fixed" \
        --report "$report" \
        --rule "$RULE" 2>&1
    count=$((count + 1))
done

echo "完成：处理了 $count 个文件，输出在 $OUT_DIR"
