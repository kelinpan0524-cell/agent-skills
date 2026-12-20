#!/usr/bin/env bash
# industrial-doc-translate 环境体检、首次引导探测、统一解释器运行、按需组件安装与离线自检入口
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SKILL_DIR="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
STATE_DIR="${INDUSTRIAL_TRANSLATE_STATE_DIR:-${HOME}/.local/share/industrial-doc-translate}"
VENV_DIR="${INDUSTRIAL_TRANSLATE_VENV:-${STATE_DIR}/.venv}"
PROFILE_FILE="${STATE_DIR}/.setup_profile.json"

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

venv_python_path() {
  if [ -x "${VENV_DIR}/bin/python" ]; then
    printf '%s\n' "${VENV_DIR}/bin/python"
  elif [ -e "${VENV_DIR}/Scripts/python.exe" ]; then
    printf '%s\n' "${VENV_DIR}/Scripts/python.exe"
  else
    printf '%s\n' "${VENV_DIR}/bin/python"
  fi
}

ensure_venv() {
  mkdir -p "${STATE_DIR}" || return $?
  local vpy
  vpy="$(venv_python_path)"
  if [ -x "${vpy}" ] || [ -f "${vpy}" ]; then
    printf '%s\n' "${vpy}"
    return 0
  fi
  if command -v uv >/dev/null 2>&1; then
    echo "== 使用 uv 创建独立 Python 3.12 环境：${VENV_DIR}" >&2
    uv venv --python 3.12 "${VENV_DIR}" >&2 || return $?
  else
    local sys_py
    sys_py="$(command -v python3 || command -v python || true)"
    if [ -z "${sys_py}" ]; then
      echo "✗ 未检测到 uv 或 python3，无法创建虚拟环境。" >&2
      return 1
    fi
    echo "== 未检测到 uv，改用 ${sys_py} -m venv 创建独立环境：${VENV_DIR}" >&2
    "${sys_py}" -m venv "${VENV_DIR}" >&2 || return $?
  fi
  venv_python_path
}

pip_install_into_venv() {
  local vpy="$1"
  shift
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "${vpy}" "$@"
  else
    "${vpy}" -m pip install --upgrade "$@"
  fi
}

write_setup_profile() {
  local preset="$1"
  local comps_csv="$2"
  mkdir -p "${STATE_DIR}"
  local py
  py="$(pick_python)" || return $?
  "${py}" - "${PROFILE_FILE}" "${preset}" "${comps_csv}" <<'PY'
import datetime, json, pathlib, platform, sys

target = pathlib.Path(sys.argv[1])
preset = sys.argv[2]
new_comps = [c.strip() for c in sys.argv[3].split(",") if c.strip()]
existing = []
if target.is_file():
    try:
        old = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(old.get("components"), list):
            existing = [str(x) for x in old["components"] if str(x).strip()]
    except Exception:
        pass
merged = list(dict.fromkeys(existing + new_comps)) if preset != "minimal" else []
payload = {
    "schema_version": 1,
    "skill_version": "1.3.0",
    "preset": preset,
    "os": platform.system().lower(),
    "components": merged,
    "configured_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
}

run_first_run_check() {
  local py
  py="$(pick_python)" || return $?
  "${py}" - "${SCRIPT_DIR}" "${VENV_DIR}" "${PROFILE_FILE}" <<'PY'
import json, os, pathlib, platform, shutil, subprocess, sys

script_dir = pathlib.Path(sys.argv[1])
venv_dir = pathlib.Path(sys.argv[2])
profile_file = pathlib.Path(sys.argv[3])

probe_out = subprocess.run(
    [sys.executable, str(script_dir / "probe.py"), "--env-only"],
    capture_output=True, text=True, check=True,
)
env_report = json.loads(probe_out.stdout)
mods = env_report.get("python_modules") or {}
bins = env_report.get("cli_tools") or {}

sys_os = platform.system().lower()
ram_gb = None
try:
    if sys_os == "darwin":
        r = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3)
        if r.returncode == 0:
            ram_gb = round(int(r.stdout.strip()) / (1024 ** 3), 1)
    elif pathlib.Path("/proc/meminfo").is_file():
        for ln in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.startswith("MemTotal:"):
                kb = int(ln.split()[1])
                ram_gb = round(kb / (1024 ** 2), 1)
                break
except Exception:
    pass

in_container = (
    pathlib.Path("/.dockerenv").exists()
    or pathlib.Path("/run/.containerenv").exists()
    or ".doubao/agent_mode" in str(script_dir)
    or any(os.environ.get(k) for k in ("DOUBAO_WORK", "DOUBAO_SANDBOX", "COZE_SANDBOX", "CODESPACES", "CLOUD_DESKTOP"))
)
if not in_container and sys_os == "linux" and pathlib.Path("/proc/1/cgroup").is_file():
    cg = pathlib.Path("/proc/1/cgroup").read_text(encoding="utf-8", errors="ignore").lower()
    if any(tok in cg for tok in ("docker", "kubepods", "containerd", "sandbox")):
        in_container = True

env_kind = "cloud_desktop" if in_container else "local_desktop"
unlocked = env_report.get("unlocked") or {}
venv_ready = (venv_dir / "bin" / "python").is_file() or (venv_dir / "Scripts" / "python.exe").is_file()
core_lite_ok = bool(unlocked.get("L2_ooxml_lxml_inplace")) and bool(unlocked.get("L2_pdf_pymupdf"))
ocr_ok = bool(unlocked.get("L2_ocr_rapidocr"))
chrome_ok = bool(unlocked.get("L1_browser_beautify"))
typst_ok = bool(unlocked.get("L3_typst"))
babeldoc_ok = bool(unlocked.get("L3_babeldoc"))
libreoffice_ok = bool(unlocked.get("L3_libreoffice"))
docling_ok = bool(unlocked.get("L3_docling"))

profile_data = None
if profile_file.is_file():
    try:
        profile_data = json.loads(profile_file.read_text(encoding="utf-8"))
    except Exception:
        profile_data = None

is_first_run = (profile_data is None) and (not venv_ready)
if env_kind == "cloud_desktop":
    rec_preset = "minimal"
    rec_comps = []
else:
    rec_preset = "core-lite"
    rec_comps = ["core-lite"]

components = {
    "core-lite": {
        "installed": core_lite_ok,
        "recommended": env_kind == "local_desktop",
        "size_hint": "~90 MB（推荐，零 PyTorch）",
        "label": "高保真原位翻译核心（Word/Excel/PDF 手术级回填，独立 .venv 不污染系统；图纸/扫描件默认走豆包/宿主多模态视觉模型）",
    },
    "chrome": {
        "installed": chrome_ok,
        "recommended": False,
        "size_hint": "复用系统已有 Chrome/Chromium",
        "label": "精美双语排版 PDF 渲染（已装 Chrome 自动零配置复用）",
    },
    "libreoffice": {
        "installed": libreoffice_ok,
        "recommended": False,
        "size_hint": "~600 MB（可选）",
        "label": "老格式 .doc/.xls 转换与 Word/Excel 转 PDF 验真",
    },
    "typst": {
        "installed": typst_ok,
        "recommended": False,
        "size_hint": "~40 MB（可选）",
        "label": "百页多语种手册秒级双语排版引擎",
    },
    "babeldoc": {
        "installed": babeldoc_ok,
        "recommended": False,
        "size_hint": "~200 MB（可选）",
        "label": "复杂多栏数字 PDF 原样直翻（pdf2zh-next）",
    },
    "ocr": {
        "installed": ocr_ok,
        "recommended": False,
        "size_hint": "~150 MB（仅纯离线兜底可选）",
        "label": "本机离线 RapidOCR（默认优先走豆包/宿主多模态视觉模型识图，通常无需安装）",
    },
}

out = {
    "is_first_run": is_first_run,
    "setup_profile_present": profile_data is not None,
    "setup_profile": profile_data,
    "environment": env_kind,
    "os": sys_os,
    "ram_gb": ram_gb,
    "has_uv": bool(shutil.which("uv")),
    "venv_dir": str(venv_dir),
    "venv_ready": venv_ready,
    "recommended_preset": rec_preset,
    "recommended_components": rec_comps,
    "vision_first_policy": "图片、工程图纸与扫描 PDF 默认优先走豆包或宿主多模态视觉模型结合 5 套工业词库直接识图翻译，不再推荐安装依赖 PyTorch 的 Docling。",
    "components": components,
    "unlocked": env_report.get("unlocked") or {},
}
print(json.dumps(out, ensure_ascii=False, indent=2))
PY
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
  "${py}" - "${SKILL_DIR}" "${SCRIPT_DIR}" <<'PY'
import json, pathlib, py_compile, subprocess, sys, tempfile

skill_dir = pathlib.Path(sys.argv[1])
script_dir = pathlib.Path(sys.argv[2])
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
    frc = subprocess.run(
        ["bash", str(script_dir / "doctor.sh"), "--first-run-check"],
        capture_output=True, text=True, check=True,
    )
    frc_obj = json.loads(frc.stdout)
    assert "is_first_run" in frc_obj and "components" in frc_obj and "recommended_preset" in frc_obj
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/glossary_qa.py"), "--self-test",
         "--packs", ",".join(str(p) for p in packs)],
        capture_output=True, text=True, check=True,
    )
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/manifest.py"), "--self-test"],
        capture_output=True, text=True, check=True,
    )
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/crop_visuals.py"), "--self-test"],
        capture_output=True, text=True, check=True,
    )
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/render_bilingual_doc.py"), "--self-test"],
        capture_output=True, text=True, check=True,
    )
    subprocess.run(
        [sys.executable, str(skill_dir / "scripts/render_preserve_layout.py"), "--self-test"],
        capture_output=True, text=True, check=True,
    )
print(f"OK industrial-doc-translate offline self-test passed ({len(packs)} packs, {len(py_scripts)} scripts)")
PY
}

setup_core_lite() {
  local venv_py
  venv_py="$(ensure_venv)" || return $?
  echo "== 安装轻量高保真核心依赖（不含本地 OCR，约 90MB）：${VENV_DIR}"
  pip_install_into_venv "${venv_py}" \
    lxml pymupdf pdfplumber pikepdf pypdfium2 \
    openpyxl python-docx docxtpl \
    pillow pyyaml httpx openai || return $?
  echo "✓ 核心高保真环境已就绪：${VENV_DIR}"
}

setup_ocr() {
  local venv_py
  venv_py="$(ensure_venv)" || return $?
  echo "== 安装可选本地离线 OCR 组件（RapidOCR + ONNX，约 150MB）：${VENV_DIR}"
  pip_install_into_venv "${venv_py}" \
    opencv-python-headless rapidocr onnxruntime || return $?
  echo "✓ 本地离线 OCR 组件已就绪"
}

setup_core() {
  setup_core_lite || return $?
  setup_ocr || return $?
  write_setup_profile "core" "core-lite,ocr" || return $?
  echo "✓ 本机推荐核心环境已就绪：${VENV_DIR}"
}

setup_babeldoc() {
  if command -v pdf2zh_next >/dev/null 2>&1; then
    echo "✓ pdf2zh_next 已安装，跳过"
    return 0
  fi
  if command -v uv >/dev/null 2>&1; then
    uv tool install --python 3.12 pdf2zh-next || return $?
  else
    echo "✗ 安装 babeldoc 需要 uv（https://docs.astral.sh/uv/）" >&2
    return 1
  fi
}

setup_docling() {
  echo "⚠ 提示：docling 依赖 PyTorch（约 1.5GB），在老 Intel Mac、非 3.12 Python 或部分 Windows/云电脑上易出现兼容问题；日常扫描件与复杂表格建议直接用豆包/宿主多模态视觉模型翻译。"
  if command -v docling >/dev/null 2>&1; then
    echo "✓ docling 已安装，跳过"
    return 0
  fi
  if command -v uv >/dev/null 2>&1; then
    uv tool install --python 3.12 docling || return $?
  else
    echo "✗ 安装 docling 需要 uv（https://docs.astral.sh/uv/）" >&2
    return 1
  fi
}

setup_typst() {
  if command -v typst >/dev/null 2>&1; then
    echo "✓ typst 已安装，跳过"
    return 0
  fi
  if [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
    brew install typst || return $?
  else
    echo "ℹ 请按当前系统包管理器安装 typst（https://github.com/typst/typst）"
  fi
}

setup_libreoffice() {
  if command -v soffice >/dev/null 2>&1; then
    echo "✓ libreoffice (soffice) 已安装，跳过"
    return 0
  fi
  if [ "$(uname -s)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
    brew install --cask libreoffice || return $?
  else
    echo "ℹ 请按当前系统包管理器安装 LibreOffice（apt/dnf/winget）"
  fi
}

setup_pro() {
  echo "== 按需安装高阶可选工具（已默认跳过含 PyTorch 兼容风险的 docling；如需离线 docling 请单独执行 --setup docling）"
  setup_babeldoc || return $?
  setup_typst || return $?
  setup_libreoffice || return $?
  write_setup_profile "pro" "babeldoc,typst,libreoffice" || return $?
  echo "✓ 高阶可选工具检查与安装完成"
}

setup_custom() {
  local comps_csv="${1:-}"
  if [ -z "${comps_csv}" ]; then
    echo "用法：bash doctor.sh --setup custom --components core-lite,ocr,libreoffice,babeldoc,typst,docling" >&2
    return 2
  fi
  local IFS=','
  local comp
  local installed_list=""
  for comp in ${comps_csv}; do
    comp="$(printf '%s' "${comp}" | tr -d '[:space:]')"
    [ -z "${comp}" ] && continue
    case "${comp}" in
      minimal)
        write_setup_profile "minimal" "" || return $?
        echo "✓ 已设为零安装轻量模式（L0 标准库 + 云端/Agent 原生识图）"
        return 0
        ;;
      core-lite) setup_core_lite || return $? ;;
      ocr) setup_ocr || return $? ;;
      core)
        setup_core_lite || return $?
        setup_ocr || return $?
        ;;
      babeldoc) setup_babeldoc || return $? ;;
      typst) setup_typst || return $? ;;
      libreoffice) setup_libreoffice || return $? ;;
      docling) setup_docling || return $? ;;
      *)
        echo "✗ 未知可选组件：${comp}（支持：minimal,core-lite,ocr,core,babeldoc,typst,libreoffice,docling）" >&2
        return 2
        ;;
    esac
    installed_list="${installed_list:+${installed_list},}${comp}"
  done
  write_setup_profile "custom" "${installed_list}" || return $?
  echo "✓ 自定义组件安装完成：${installed_list}"
}

case "${1:-}" in
  run)
    shift
    run_script "$@"
    ;;
  --self-test)
    run_self_test
    ;;
  --first-run-check)
    run_first_run_check
    ;;
  --setup)
    case "${2:-}" in
      minimal)
        write_setup_profile "minimal" "" || exit $?
        echo "✓ 已记录零安装轻量模式配置：${PROFILE_FILE}"
        ;;
      core-lite)
        setup_core_lite || exit $?
        write_setup_profile "core-lite" "core-lite" || exit $?
        ;;
      ocr)
        setup_ocr || exit $?
        write_setup_profile "custom" "ocr" || exit $?
        ;;
      core) setup_core || exit $? ;;
      typst)
        setup_typst || exit $?
        write_setup_profile "custom" "typst" || exit $?
        ;;
      babeldoc)
        setup_babeldoc || exit $?
        write_setup_profile "custom" "babeldoc" || exit $?
        ;;
      libreoffice)
        setup_libreoffice || exit $?
        write_setup_profile "custom" "libreoffice" || exit $?
        ;;
      docling)
        setup_docling || exit $?
        write_setup_profile "custom" "docling" || exit $?
        ;;
      pro) setup_pro || exit $? ;;
      all)
        setup_core_lite || exit $?
        setup_pro || exit $?
        write_setup_profile "all" "core-lite,babeldoc,typst,libreoffice" || exit $?
        ;;
      custom)
        if [ "${3:-}" = "--components" ]; then
          setup_custom "${4:-}" || exit $?
        else
          setup_custom "${3:-}" || exit $?
        fi
        ;;
      *)
        echo "用法：bash doctor.sh --setup minimal|core-lite|core|ocr|typst|babeldoc|libreoffice|docling|pro|all|custom --components <列表>" >&2
        exit 2
        ;;
    esac
    ;;
  -h|--help)
    cat <<'HELP'
用法：
  bash "$SKILL_DIR/scripts/doctor.sh"                                  体检当前环境与已解锁档位（只读）
  bash "$SKILL_DIR/scripts/doctor.sh" --first-run-check                首次运行环境识别与可选组件推荐（只读 JSON）
  bash "$SKILL_DIR/scripts/doctor.sh" run <script.py> [args...]        用独立 .venv（无则回退系统 Python）运行脚本
  bash "$SKILL_DIR/scripts/doctor.sh" --self-test                      离线自检（不联网、不改本机）
  bash "$SKILL_DIR/scripts/doctor.sh" --setup minimal|core-lite|core   按需配置（零安装 / 推荐本机轻量核心 / 含纯离线OCR）
  bash "$SKILL_DIR/scripts/doctor.sh" --setup custom --components ...  自选安装任意可选组件组合（core-lite,typst,babeldoc,libreoffice,ocr）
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
