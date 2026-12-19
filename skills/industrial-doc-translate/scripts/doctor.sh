#!/usr/bin/env bash
# industrial-doc-translate 环境体检、统一解释器运行、按需安装与离线自检入口
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SKILL_DIR="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
VENV_DIR="${INDUSTRIAL_TRANSLATE_VENV:-${HOME}/.local/share/industrial-doc-translate/.venv}"

pick_python() {
  if [ -x "${VENV_DIR}/bin/python" ]; then
    printf '%s\n' "${VENV_DIR}/bin/python"
  elif [ -x "${VENV_DIR}/Scripts/python.exe" ]; then
    printf '%s\n' "${VENV_DIR}/Scripts/python.exe"
  elif [ -f "${VENV_DIR}/Scripts/python.exe" ]; then
    printf '%s\n' "${VENV_DIR}/Scripts/python.exe"
  elif command -v python3 >/dev/null 2>&1; then
    command -v python3
  elif command -v python >/dev/null 2>&1; then
    command -v python
  else
    echo "✗ 未找到 python3 / python，请先安装 Python 3.10+" >&2
    return 1
  fi
}

run_script() {
  if [ $# -lt 1 ]; then
    echo "用法：bash doctor.sh run <script.py> [args...]" >&2
    exit 2
  fi
  local target="$1"
  shift
  if [ -f "${SCRIPT_DIR}/${target}" ]; then
    target="${SCRIPT_DIR}/${target}"
  elif [ ! -f "${target}" ]; then
    echo "✗ 找不到脚本：${target}" >&2
    exit 2
  fi
  local py
  py="$(pick_python)" || exit $?
  exec "${py}" "${target}" "$@"
}

run_self_test() {
  local py
  py="$(pick_python)" || return $?
  "${py}" - "${SKILL_DIR}" <<'PY'
import json, pathlib, py_compile, subprocess, sys, tempfile

skill_dir = pathlib.Path(sys.argv[1])
expected_packs = [
    "L0-industrial-core.json",
    "auto-chassis-mfg.json",
    "mfg-process-materials.json",
    "quality-iatf16949.json",
    "trade-logistics.json",
]
packs = [skill_dir / "packs" / name for name in expected_packs]
for p in packs:
    assert p.is_file(), f"missing pack {p}"
    data = json.loads(p.read_text(encoding="utf-8"))
    assert "pack_id" in data and "schema_version" in data, f"bad pack {p}"

py_scripts = sorted((skill_dir / "scripts").glob("*.py"))
assert len(py_scripts) >= 7, f"expected >=7 python scripts, found {len(py_scripts)}"

with tempfile.TemporaryDirectory(prefix="idt_selftest_") as td:
    td_path = pathlib.Path(td)
    for sp in py_scripts:
        py_compile.compile(str(sp), cfile=str(td_path / f"{sp.stem}.pyc"), doraise=True)
    out_probe = td_path / "probe.json"
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/probe.py"), "--env-only", "--out", str(out_probe)],
        capture_output=True, text=True, check=True,
    )
    rep = json.loads(out_probe.read_text(encoding="utf-8"))
    assert rep["unlocked"]["L0_stdlib_core"] is True
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/glossary_qa.py"), "--self-test",
         "--packs", ",".join(str(p) for p in packs)],
        capture_output=True, text=True, check=True,
    )
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/manifest.py"), "--self-test"],
        capture_output=True, text=True, check=True,
    )
print(f"OK industrial-doc-translate offline self-test passed ({len(packs)} packs, {len(py_scripts)} scripts)")
PY
}

setup_core() {
  if ! command -v uv >/dev/null 2>&1; then
    echo "✗ 未检测到 uv，请先安装 uv（https://docs.astral.sh/uv/）或使用 pip 创建虚拟环境。" >&2
    return 1
  fi
  mkdir -p "$(dirname "${VENV_DIR}")" || return $?
  echo "== 创建独立 Python 3.12 环境：${VENV_DIR}"
  uv venv --python 3.12 "${VENV_DIR}" || return $?
  local venv_py="${VENV_DIR}/bin/python"
  if [ ! -e "${venv_py}" ] && [ -e "${VENV_DIR}/Scripts/python.exe" ]; then
    venv_py="${VENV_DIR}/Scripts/python.exe"
  fi
  echo "== 安装推荐本机核心依赖（不污染全局 Python）"
  uv pip install --python "${venv_py}" \
    lxml pymupdf pdfplumber pikepdf pypdfium2 \
    openpyxl python-docx docxtpl \
    pillow opencv-python-headless rapidocr onnxruntime \
    pyyaml httpx openai || return $?
  echo "✓ 本机核心环境已就绪：${VENV_DIR}"
}

setup_pro() {
  echo "== 按需安装高阶可选工具（跳过已安装项）"
  if command -v uv >/dev/null 2>&1; then
    if ! command -v pdf2zh_next >/dev/null 2>&1; then
      uv tool install --python 3.12 pdf2zh-next || return $?
    fi
    if ! command -v docling >/dev/null 2>&1; then
      uv tool install --python 3.12 docling || return $?
    fi
  else
    echo "⚠ 未检测到 uv，跳过 pdf2zh-next 与 docling"
  fi
  if [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
    if ! command -v typst >/dev/null 2>&1; then
      brew install typst || return $?
    fi
    if ! command -v soffice >/dev/null 2>&1; then
      brew install --cask libreoffice || return $?
    fi
  else
    echo "ℹ 非 macOS 或未装 Homebrew，如需 typst / libreoffice 请按系统包管理器按需安装。"
  fi
  echo "✓ 高阶可选工具检查与安装完成"
}

case "${1:-}" in
  run)
    shift
    run_script "$@"
    ;;
  --self-test)
    run_self_test
    ;;
  --setup)
    case "${2:-}" in
      core) setup_core || exit $? ;;
      pro) setup_pro || exit $? ;;
      all)
        setup_core || exit $?
        setup_pro || exit $?
        ;;
      *) echo "用法：bash doctor.sh --setup core|pro|all" >&2; exit 2 ;;
    esac
    ;;
  -h|--help)
    cat <<'HELP'
用法：
  bash "$SKILL_DIR/scripts/doctor.sh"                           体检当前环境与已解锁档位（只读）
  bash "$SKILL_DIR/scripts/doctor.sh" run <script.py> [args...] 用独立 .venv（无则回退系统 Python）运行脚本
  bash "$SKILL_DIR/scripts/doctor.sh" --self-test               离线自检（不联网、不改本机）
  bash "$SKILL_DIR/scripts/doctor.sh" --setup core|pro|all      按需安装本机核心环境或高阶可选工具
HELP
    ;;
  "")
    PY="$(pick_python)" || exit $?
    "${PY}" "${SCRIPT_DIR}/probe.py" --env-only
    ;;
  *)
    echo "未知参数：${1}" >&2
    exit 2
    ;;
esac
