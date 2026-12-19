#!/usr/bin/env bash
# industrial-doc-translate 环境体检、按需安装与离线自检入口
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SKILL_DIR="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
VENV_DIR="${INDUSTRIAL_TRANSLATE_VENV:-${HOME}/.local/share/industrial-doc-translate/.venv}"

pick_python() {
  if [ -x "${VENV_DIR}/bin/python" ]; then
    printf '%s\n' "${VENV_DIR}/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    command -v python3
  else
    echo "✗ 未找到 python3，请先安装 Python 3.10+" >&2
    return 1
  fi
}

run_self_test() {
  local py
  py="$(pick_python)"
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
    # 0. 全量脚本语法编译校验（写入临时目录，不污染仓库）
    for sp in py_scripts:
        py_compile.compile(str(sp), cfile=str(td_path / f"{sp.stem}.pyc"), doraise=True)
    # 1. probe --env-only
    out_probe = td_path / "probe.json"
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/probe.py"), "--env-only", "--out", str(out_probe)],
        capture_output=True, text=True, check=True,
    )
    rep = json.loads(out_probe.read_text(encoding="utf-8"))
    assert rep["unlocked"]["L0_stdlib_core"] is True
    # 2. glossary_qa self-check（加载全部 5 个内置词库）
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/glossary_qa.py"), "--self-test",
         "--packs", ",".join(str(p) for p in packs)],
        capture_output=True, text=True, check=True,
    )
    # 3. manifest self-check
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
    exit 1
  fi
  mkdir -p "$(dirname "${VENV_DIR}")"
  echo "== 创建独立 Python 3.12 环境：${VENV_DIR}"
  uv venv --python 3.12 "${VENV_DIR}"
  echo "== 安装推荐本机核心依赖（不污染全局 Python）"
  uv pip install --python "${VENV_DIR}/bin/python" \
    lxml pymupdf pdfplumber pikepdf pypdfium2 \
    openpyxl python-docx docxtpl \
    pillow opencv-python-headless rapidocr onnxruntime \
    pyyaml httpx openai
  echo "✓ 本机核心环境已就绪：${VENV_DIR}"
}

setup_pro() {
  echo "== 按需安装高阶可选工具（跳过已安装项）"
  if command -v uv >/dev/null 2>&1; then
    command -v pdf2zh_next >/dev/null 2>&1 || uv tool install --python 3.12 pdf2zh-next
    command -v docling >/dev/null 2>&1 || uv tool install --python 3.12 docling
  else
    echo "⚠ 未检测到 uv，跳过 pdf2zh-next 与 docling"
  fi
  if [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
    command -v typst >/dev/null 2>&1 || brew install typst
    command -v soffice >/dev/null 2>&1 || brew install --cask libreoffice
  else
    echo "ℹ 非 macOS 或未装 Homebrew，如需 typst / libreoffice 请按系统包管理器按需安装。"
  fi
  echo "✓ 高阶可选工具检查与安装完成"
}

case "${1:-}" in
  --self-test)
    run_self_test
    ;;
  --setup)
    case "${2:-}" in
      core) setup_core ;;
      pro) setup_pro ;;
      all) setup_core && setup_pro ;;
      *) echo "用法：bash doctor.sh --setup core|pro|all" >&2; exit 2 ;;
    esac
    ;;
  -h|--help)
    cat <<'HELP'
用法：
  bash "$SKILL_DIR/scripts/doctor.sh"               体检当前环境与已解锁档位（只读）
  bash "$SKILL_DIR/scripts/doctor.sh" --self-test   离线自检（不联网、不改本机）
  bash "$SKILL_DIR/scripts/doctor.sh" --setup core  按需安装独立本机核心 Python 环境
  bash "$SKILL_DIR/scripts/doctor.sh" --setup pro   按需安装高阶可选工具（BabelDOC/Typst/Docling/LibreOffice）
HELP
    ;;
  "")
    PY="$(pick_python)"
    "${PY}" "${SCRIPT_DIR}/probe.py" --env-only
    ;;
  *)
    echo "未知参数：${1}" >&2
    exit 2
    ;;
esac
