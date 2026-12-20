#!/usr/bin/env python3
"""
多样式翻译选型对比预览生成器（供客户在批量翻译前直观预览并选择模式）：
  1) --build-builtin-demo：用 100% 虚构双栏德英工业规范扫描页，真实跑通
     「原版式保护模式」「图文双语重排版」「图文纯中文重排版」三种引擎，输出对比大图与自包含交互 HTML；
  2) --compare：把客户任意真实文件第 1 页试跑出的原件与各模式预览图拼装为统一对比图与交互 HTML。
"""
from __future__ import annotations

import argparse, base64, html, io, json, sys, tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crop_visuals as cv, probe as pr, render_beautify as rb, render_bilingual_doc as rbd, render_preserve_layout as rpl  # noqa: E402


def _img_to_data_uri(path: Path, max_width: int = 1050) -> str:
    try:
        from PIL import Image  # type: ignore
        with Image.open(path) as im:
            rgb = im.convert("RGB")
            if rgb.width > max_width:
                nh = max(1, int(round(rgb.height * (max_width / rgb.width))))
                rgb = rgb.resize((max_width, nh), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=86, optimize=True)
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        ext = path.suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else (f"image/{ext}" if ext in ("png", "webp") else "image/png")
        return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _render_synthetic_scan_source(dst_png: Path) -> Path:
    """Render a 100% fictional German/English scanned standard page via Chrome -> PNG."""
    demo_html = dst_png.with_suffix(".html")
    demo_html.write_text("""<!doctype html><html lang="de"><head><meta charset="utf-8"/><style>
      @page { size: A4 portrait; margin: 0; }
      * { box-sizing: border-box; }
      body { margin: 0; width: 1000px; height: 1414px; background: #fbfbfa; color: #111827;
             font-family: "Helvetica Neue", Arial, "DejaVu Sans", sans-serif; padding: 0; position: relative; }
      .blk { position: absolute; }
      .top-rule { left: 50px; top: 36px; width: 900px; height: 68px; display: flex; justify-content: space-between;
                  border-bottom: 2px solid #1e293b; padding-bottom: 8px; font-size: 13px; }
      .doc-id { text-align: right; line-height: 1.35; color: #334155; }
      .doc-id strong { font-size: 16px; color: #0f172a; }
      .h1 { font-size: 20px; font-weight: 700; margin: 0; line-height: 1.25; }
      .h2 { font-size: 14.5px; font-weight: 700; margin: 0; line-height: 1.3; }
      .p { font-size: 13.2px; line-height: 1.48; margin: 0; }
      .hl { background: #fef08a; padding: 4px 6px; }
      .sec-label { font-size: 14px; font-weight: 700; display: flex; justify-content: space-between; align-items: center; }
      .fig-box { border: 1.5px solid #1e293b; background: #ffffff; padding: 10px 14px 8px; }
      .fig-cap { display: flex; justify-content: space-between; font-size: 12.5px; font-weight: 700; margin-bottom: 6px; border-bottom: 1px solid #cbd5e1; padding-bottom: 4px; }
      table.num { width: 100%; border-collapse: collapse; background: #fff; font-size: 12.6px; }
      table.num th, table.num td { border: 1.2px solid #1e293b; padding: 7px 8px; text-align: center; }
      table.num th { background: #f1f5f9; font-weight: 700; }
      .foot { left: 50px; top: 1320px; width: 900px; border-top: 1px solid #94a3b8; padding-top: 8px;
              font-size: 11.5px; color: #475569; display: flex; justify-content: space-between; }
    </style></head><body>
      <div class="blk top-rule">
        <div><strong>WERKNORM / COMPANY STANDARD</strong><br/>Fertigungsrichtlinie · Manufacturing Directive</div>
        <div class="doc-id"><strong>DEMO-NORM 64: 2026-03</strong><br/>Sprache / Language: de/en<br/>Seite / Page: 1 (1)</div>
      </div>
      <div class="blk h1" style="left:50px;top:124px;width:430px;height:32px;">Zentrierbohrung &amp; Aufnahme</div>
      <div class="blk h1" style="left:515px;top:124px;width:435px;height:32px;">Centering Hole &amp; Support</div>
      <div class="blk h2" style="left:50px;top:170px;width:430px;height:24px;">1.1 Geltungsbereich</div>
      <div class="blk h2" style="left:515px;top:170px;width:435px;height:24px;">1.1 Scope of Application</div>
      <div class="blk p hl" style="left:50px;top:198px;width:430px;height:74px;">Diese Demo-Werknorm gilt für Wellen und Lagerzapfen, sofern in technischen Zeichnungen auf diese Norm verwiesen wird.</div>
      <div class="blk p hl" style="left:515px;top:198px;width:435px;height:74px;">This demo company standard applies to shafts and bearing pins whenever referenced in technical drawings.</div>
      <div class="blk h2" style="left:50px;top:288px;width:430px;height:24px;">1.2 Zweck</div>
      <div class="blk h2" style="left:515px;top:288px;width:435px;height:24px;">1.2 Purpose</div>
      <div class="blk p" style="left:50px;top:316px;width:430px;height:66px;">Festlegung der zulässigen Zentrierformen sowie der maximalen Bearbeitungs- und Prüfparameter für Erstbearbeitung.</div>
      <div class="blk p" style="left:515px;top:316px;width:435px;height:66px;">Defines permissible centering forms together with maximum machining and inspection parameters for initial machining.</div>

      <div class="blk sec-label" style="left:50px;top:404px;width:900px;height:28px;"><span>2.1 Form / Ausführung — Tabelle 1</span><span>2.1 Form &amp; Geometry — Table 1</span></div>
      <div class="blk fig-box" style="left:50px;top:440px;width:900px;height:290px;">
        <div class="fig-cap"><span>Form E (erhaben / raised)</span><span>Form V (vertieft / sunk)</span><span>Form D (ISO 6411-A)</span></div>
        <svg viewBox="0 0 860 205" width="860" height="205" xmlns="http://www.w3.org/2000/svg">
          <g stroke="#0f172a" stroke-width="2" fill="none">
            <rect x="20" y="18" width="230" height="162" stroke="#94a3b8" stroke-dasharray="4 3"/>
            <path d="M55 38 L165 38 L165 75 L205 100 L165 125 L165 162 L55 162 Z" fill="#f8fafc"/>
            <line x1="35" y1="100" x2="230" y2="100" stroke="#475569" stroke-dasharray="8 4 2 4"/>
            <text x="80" y="32" font-size="13" fill="#0f172a" stroke="none">Ø d1 = 6.0 ±0.1</text>
            <text x="172" y="156" font-size="12" fill="#0f172a" stroke="none">X (Bezug)</text>
            <rect x="315" y="18" width="230" height="162" stroke="#94a3b8" stroke-dasharray="4 3"/>
            <path d="M350 38 L495 38 L495 70 L455 100 L495 130 L495 162 L350 162 Z" fill="#f8fafc"/>
            <line x1="330" y1="100" x2="525" y2="100" stroke="#475569" stroke-dasharray="8 4 2 4"/>
            <text x="378" y="32" font-size="13" fill="#0f172a" stroke="none">60° ±1° / R 2 MAX</text>
            <text x="458" y="156" font-size="12" fill="#0f172a" stroke="none">t = 3.5</text>
            <rect x="610" y="18" width="230" height="162" stroke="#94a3b8" stroke-dasharray="4 3"/>
            <path d="M645 38 L790 38 L790 80 L760 100 L790 120 L790 162 L645 162 Z" fill="#f8fafc"/>
            <line x1="625" y1="100" x2="820" y2="100" stroke="#475569" stroke-dasharray="8 4 2 4"/>
            <text x="665" y="32" font-size="13" fill="#0f172a" stroke="none">Ra 1.6 / DIN 332-A</text>
            <text x="748" y="156" font-size="12" fill="#0f172a" stroke="none">X</text>
          </g>
        </svg>
        <div style="display:flex;justify-content:space-between;font-size:12px;color:#334155;margin-top:4px;">
          <span>X = Aufnahme für Kontrolle und Erstbearbeitung</span>
          <span>X = Support for control and initial machining</span>
        </div>
      </div>

      <div class="blk sec-label" style="left:50px;top:762px;width:900px;height:28px;"><span>2.2 Maße — Tabelle 2 (Nennwerte &amp; Toleranzen)</span><span>2.2 Dimensions — Table 2 (Nominal &amp; Tolerances)</span></div>
      <div class="blk" style="left:50px;top:800px;width:900px;height:230px;">
        <table class="num" style="table-layout:fixed;">
          <colgroup><col style="width:12%"/><col style="width:12%"/><col style="width:16%"/><col style="width:8%"/><col style="width:8%"/><col style="width:8%"/><col style="width:9%"/><col style="width:27%"/></colgroup>
          <thead>
            <tr><th colspan="2">Nennmaß D / Nominal D (mm)</th><th>Schaftende / End</th><th colspan="3">Form E (mm)</th><th>Form V</th><th>Form D</th></tr>
            <tr><th>≥</th><th>&lt;</th><th>r<sub>max</sub></th><th>d<sub>1</sub><sup>+1</sup></th><th>d<sub>2</sub><sup>+1</sup></th><th>T<sup>+1</sup></th><th>d<sub>1</sub></th><th>Bezeichnung / Designation</th></tr>
          </thead>
          <tbody>
            <tr><td>13</td><td>20</td><td>1,0</td><td>5</td><td>7</td><td>3</td><td>7</td><td>DIN 332-A 2,5 × 5,3</td></tr>
            <tr><td>20</td><td>30</td><td>1,5</td><td>7</td><td>11</td><td>6</td><td>7</td><td>DIN 332-A 3,15 × 6,7</td></tr>
            <tr><td>30</td><td>43</td><td>2,0</td><td>10</td><td>16</td><td>8</td><td>7</td><td>DIN 332-A 3,15 × 6,7</td></tr>
            <tr><td>43</td><td>—</td><td>2,0</td><td>20</td><td>26</td><td>8</td><td>7</td><td>DIN 332-A 3,15 × 6,7</td></tr>
          </tbody>
        </table>
      </div>
      <div class="blk p" style="left:50px;top:1062px;width:430px;height:60px;"><strong>3 Kennzeichnung：</strong>Die vereinfachte Darstellung erfolgt in Anlehnung an DIN ISO 6411.</div>
      <div class="blk p" style="left:515px;top:1062px;width:435px;height:60px;"><strong>3 Identification:</strong> The simplified mark is written in compliance with DIN ISO 6411.</div>
      <div class="blk foot">
        <span>Änderung: Geltungsbereich aktualisiert / Scope updated (DEMO FICTIONAL SAMPLE)</span>
        <span>Deutscher Text ist bindend / German text certified</span>
      </div>
    </body></html>""", encoding="utf-8")
    chrome = pr.find_chrome()
    if not chrome:
        raise RuntimeError("生成内置可视化对比预览图需要本机 Chrome/Chromium。")
    ok, err = rb._run_cmd_atomic(
        lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                    "--force-device-scale-factor=2", "--window-size=1000,1414", "--virtual-time-budget=2000",
                    f"--screenshot={tp}", demo_html.resolve().as_uri()],
        dst_png, timeout=45,
    )
    if not ok:
        raise RuntimeError(f"渲染虚构扫描源图失败：{err[:200]}")
    return dst_png


def build_comparison_board(
    items: list[dict[str, Any]],
    out_html: Path,
    out_png: Path | None = None,
    *,
    source_image: Path | None = None,
    title: str = "扫描件 / 图文 PDF 多种翻译样式对比预览（请选型后开工）",
    subtitle: str = "可编辑电子件（Word/Excel/电子版PDF）默认优先原件格式直翻，同时亦支持按需改选下方任意样式；以下 4 种样式均守住「工程图与密集数值表原图零改动，防 OCR 改错数字」。",
) -> dict[str, Any]:
    cards_html = []
    matrix_rows = []
    for idx, it in enumerate(items, 1):
        img_p = Path(it["image"]).resolve(strict=True)
        uri = _img_to_data_uri(img_p)
        badge = html.escape(str(it.get("badge") or f"样式 {idx}"))
        name = html.escape(str(it["name"]))
        acc = html.escape(str(it.get("accuracy") or "★★★★★"))
        spd = html.escape(str(it.get("speed") or "★★★★☆"))
        eff = html.escape(str(it.get("efficiency") or "★★★★☆"))
        like = html.escape(str(it.get("layout_fidelity") or "★★★★☆"))
        pros = "".join(f"<li>{html.escape(str(x))}</li>" for x in (it.get("pros") or []))
        best_for = html.escape(str(it.get("best_for") or ""))
        accent_cls = html.escape(str(it.get("accent") or "card-default"))
        matrix_rows.append(
            f"<tr><td><strong>{name}</strong></td><td>{acc}</td><td>{spd}</td><td>{eff}</td><td>{like}</td><td>{best_for}</td></tr>"
        )
        cards_html.append(
            f"<article class='cmp-card {accent_cls}'>"
            f"<div class='cmp-head'><span class='cmp-badge'>{badge}</span><h2>{name}</h2>"
            f"<div class='ratings'><span>精确度 {acc}</span><span>速度 {spd}</span><span>批量效率 {eff}</span><span>像原件 {like}</span></div></div>"
            f"<div class='cmp-meta'><strong>最适合：</strong>{best_for}</div>"
            f"<ul class='cmp-pros'>{pros}</ul>"
            f"<div class='cmp-shot'><img src='{uri}' alt='{name}' onclick='zoomImg(this.src, \"{name}\")'/></div>"
            "</article>"
        )

    src_panel = ""
    if source_image is not None and Path(source_image).is_file():
        s_uri = _img_to_data_uri(Path(source_image), max_width=760)
        src_panel = (
            "<div class='src-mini'><div class='src-mini-lbl'>原件扫描页参考（点击放大）</div>"
            f"<img src='{s_uri}' alt='原件参考' onclick='zoomImg(this.src, \"原件扫描页参考\")'/></div>"
        )

    doc_html = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"/><title>{html.escape(title)}</title><style>
      * {{ box-sizing: border-box; }}
      body {{ margin: 0; padding: 16px 20px 24px; background: #f1f5f9; color: #0f172a;
              font-family: "Helvetica Neue", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif; }}
      .hdr {{ background: #ffffff; border-top: 4px solid #1d4ed8; border-bottom: 1px solid #cbd5e1;
              padding: 14px 18px; border-radius: 6px; margin-bottom: 14px; }}
      .hdr h1 {{ margin: 0 0 4px; font-size: 19px; }}
      .hdr p {{ margin: 0; font-size: 12.5px; color: #475569; }}
      .top-band {{ display: grid; grid-template-columns: {('220px 1fr' if src_panel else '1fr')}; gap: 14px; margin-bottom: 14px; align-items: stretch; }}
      .src-mini {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px; text-align: center; }}
      .src-mini-lbl {{ font-size: 11px; font-weight: 700; color: #475569; margin-bottom: 6px; }}
      .src-mini img {{ width: 100%; max-height: 225px; object-fit: contain; border: 1px solid #e2e8f0; cursor: zoom-in; }}
      .matrix-box {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px 14px; }}
      .matrix-title {{ font-size: 13px; font-weight: 700; margin: 0 0 7px; color: #0f172a; }}
      table.mx {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
      table.mx th {{ background: #0f172a; color: #fff; padding: 6px 8px; text-align: left; font-size: 11.5px; }}
      table.mx td {{ padding: 6px 8px; border-bottom: 1px solid #e2e8f0; vertical-align: middle; }}
      table.mx tr:nth-child(even) {{ background: #f8fafc; }}
      .tip-strip {{ margin-top: 8px; padding: 6px 9px; background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 4px; font-size: 11.8px; color: #065f46; }}
      .grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; align-items: start; }}
      .cmp-card {{ background: #ffffff; border: 1px solid #cbd5e1; border-radius: 6px; overflow: hidden; display: flex; flex-direction: column; }}
      .cmp-card.card-spread {{ border-top: 4px solid #0284c7; }}
      .cmp-card.card-preserve {{ border-top: 4px solid #059669; }}
      .cmp-card.card-bilingual {{ border-top: 4px solid #1d4ed8; }}
      .cmp-card.card-mono {{ border-top: 4px solid #c8102e; }}
      .cmp-head {{ padding: 10px 14px 6px; }}
      .cmp-badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700;
                    background: #e2e8f0; color: #334155; margin-bottom: 4px; }}
      .card-spread .cmp-badge {{ background: #e0f2fe; color: #0369a1; }}
      .card-preserve .cmp-badge {{ background: #ecfdf5; color: #065f46; }}
      .card-bilingual .cmp-badge {{ background: #eff6ff; color: #1d4ed8; }}
      .card-mono .cmp-badge {{ background: #fef2f2; color: #991b1b; }}
      .cmp-head h2 {{ margin: 0 0 5px; font-size: 15px; line-height: 1.3; }}
      .ratings {{ display: flex; flex-wrap: wrap; gap: 6px 12px; font-size: 11px; color: #334155; font-weight: 600; }}
      .cmp-meta {{ padding: 5px 14px; font-size: 12px; color: #334155; background: #f8fafc; border-top: 1px solid #e2e8f0; border-bottom: 1px solid #e2e8f0; }}
      .cmp-pros {{ margin: 7px 14px; padding-left: 16px; font-size: 11.8px; color: #475569; line-height: 1.45; }}
      .cmp-shot {{ padding: 10px 12px 12px; background: #f8fafc; border-top: 1px solid #e2e8f0; text-align: center; }}
      .cmp-shot img {{ display: block; margin: 0 auto; max-width: 100%; max-height: 575px; width: auto; height: auto; border: 1px solid #cbd5e1; border-radius: 3px; cursor: zoom-in; background: #fff; }}
      #modal {{ display: none; position: fixed; inset: 0; background: rgba(15,23,42,0.86); z-index: 99; padding: 24px; overflow: auto; text-align: center; }}
      #modal img {{ max-width: 94%; max-height: 92vh; border: 2px solid #fff; border-radius: 4px; }}
      #modal .m-cap {{ color: #fff; font-size: 14px; margin-bottom: 10px; font-weight: 700; }}
    </style></head><body>
      <header class="hdr"><h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p></header>
      <section class="top-band">
        {src_panel}
        <div class="matrix-box">
          <div class="matrix-title">选型速查：精确度 · 速度 · 大批量效率 · 像原件程度（点击下方任意样张可放大细看）</div>
          <table class="mx">
            <thead><tr><th>翻译样式</th><th>数字精确度</th><th>单份速度</th><th>大批量效率</th><th>像原件程度</th><th>最适合场景</th></tr></thead>
            <tbody>{''.join(matrix_rows)}</tbody>
          </table>
          <div class="tip-strip"><strong>选型建议：</strong>大批量扫描标准（如几十~几百份）追求<strong>最高速度、最高批量效率且零贴膏药风险</strong> → 优先选<strong>样式 1（左原图 + 右中文对开）</strong>；白底干净扫描件想单页最像原件 → 选<strong>样式 2（原版式保护）</strong>；精读校对/对外留档追求最清晰排版 → 选<strong>样式 3（图文双语重排）</strong>或<strong>样式 4（纯中文重排）</strong>。</div>
        </div>
      </section>
      <section class="grid">{''.join(cards_html)}</section>
      <div id="modal" onclick="this.style.display='none'"><div class="m-cap" id="mcap"></div><img id="mimg"/></div>
      <script>function zoomImg(s,t){{document.getElementById('mimg').src=s;document.getElementById('mcap').textContent=t+'（点击任意处关闭）';document.getElementById('modal').style.display='block';}}</script>
    </body></html>"""
    rb._atomic_write_text(out_html, doc_html)

    png_ok = False
    if out_png is not None:
        chrome = pr.find_chrome()
        if chrome:
            png_ok, _ = rb._run_cmd_atomic(
                lambda tp: [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                            "--force-device-scale-factor=1.25", "--window-size=1520,2020", "--virtual-time-budget=2500",
                            f"--screenshot={tp}", out_html.resolve().as_uri()],
                out_png, timeout=60,
            )
    return {"html": str(out_html), "png": str(out_png) if png_ok else None, "cards": len(items)}


def build_builtin_demo(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="idt_demo_cmp_") as td:
        t = Path(td)
        src_png = _render_synthetic_scan_source(t / "demo_scan_p1.png")

        # 1A) 样式 1（spread 左原图 + 右中文对开）：左页完整原图不动，右页清晰中文 + 完整表头/图注导读
        spread_spec = t / "spread_spec.json"
        spread_spec.write_text(json.dumps({
            "schema": "preserve_layout_v1", "title": "DEMO-NORM 64 中心孔与定位规范（左原图 + 右中文对开）",
            "source_lang": "de/en", "target_lang": "zh",
            "pages": [{
                "page": 1,
                "text_regions": [
                    {"id": "h_l", "bbox": [48, 86, 485, 111], "src": "Zentrierbohrung & Aufnahme", "tgt": "中心孔与定位基准", "role": "heading"},
                    {"id": "s11_h", "bbox": [48, 119, 485, 138], "src": "1.1 Geltungsbereich", "tgt": "1.1 适用范围", "role": "heading"},
                    {"id": "s11_p", "bbox": [48, 139, 485, 194], "src": "Diese Demo-Werknorm...", "tgt": "本演示企业标准适用于轴类及轴承销类零件（凡技术图纸引用本标准时均须执行）。", "highlight": True},
                    {"id": "s12_h", "bbox": [48, 202, 485, 221], "src": "1.2 Zweck", "tgt": "1.2 目的", "role": "heading"},
                    {"id": "s12_p", "bbox": [48, 222, 485, 272], "src": "Festlegung der zulässigen...", "tgt": "规定允许采用的中心孔形式，以及初加工和检验用的最大加工与基准参数。"},
                    {"id": "sec21", "bbox": [48, 284, 485, 306], "src": "2.1 Form", "tgt": "2.1 结构形式 — 表 1", "role": "heading"},
                    {"id": "sec22", "bbox": [48, 537, 485, 560], "src": "2.2 Maße", "tgt": "2.2 尺寸规格 — 表 2", "role": "heading"},
                    {"id": "sec3", "bbox": [48, 749, 485, 795], "src": "3 Kennzeichnung...", "tgt": "3 标识标注：简化画法按 DIN ISO 6411 标准执行。"},
                ],
                "protected_regions": [
                    {"id": "fig_t1", "kind": "drawing", "bbox": [48, 309, 952, 518], "label": "表 1",
                     "caption_tgt": "中心孔结构形式 E（凸起式）/ V（沉孔式）/ D（ISO 6411-A）",
                     "callouts": [
                         {"label": "Form E", "src": "erhaben / raised", "tgt": "凸起式中心孔"},
                         {"label": "Form V", "src": "vertieft / sunk", "tgt": "沉孔式中心孔"},
                         {"label": "X", "src": "Aufnahme für Kontrolle", "tgt": "检验与初加工定位基准"},
                     ]},
                    {"id": "tbl_t2", "kind": "dense_table", "bbox": [48, 564, 952, 728], "label": "表 2",
                     "caption_tgt": "尺寸与公差数值矩阵（原表像素零改动，防 OCR 改错）",
                     "headers_guide": [
                         {"col": "Nennmaß D", "src": "Nominal D", "tgt": "公称直径 D", "unit": "mm"},
                         {"col": "Schaftende", "src": "End of shaft", "tgt": "轴端最大圆角 r_max", "unit": "mm"},
                         {"col": "Form E/V/D", "src": "Designation", "tgt": "各形式尺寸 d1/d2/T 及标准代号"},
                     ]},
                ],
            }],
        }, ensure_ascii=False), encoding="utf-8")
        spread_res = rpl.render_preserve_layout(src_png, spread_spec, t / "out_spread.pdf", mode="spread", theme="slate")

        # 1B) 样式 2（精细原版式保护）：正文 + 表 1 栏标题/图注 + 表 2 纯文字表头格全部原位换中文；仅锁死工程线条图与数值数据行，无需底下一大块解释区！
        pres_spec = t / "preserve_spec.json"
        pres_spec.write_text(json.dumps({
            "schema": "preserve_layout_v1", "title": "DEMO-NORM 64 中心孔与定位规范（精细原版式保护）",
            "source_lang": "de/en", "target_lang": "zh",
            "pages": [{
                "page": 1,
                "text_regions": [
                    {"id": "h_l", "bbox": [48, 86, 485, 111], "src": "Zentrierbohrung & Aufnahme", "tgt": "中心孔与定位基准", "role": "heading", "font_pt": 13.5},
                    {"id": "s11_h", "bbox": [48, 119, 485, 138], "src": "1.1 Geltungsbereich", "tgt": "1.1 适用范围", "role": "heading", "font_pt": 10.5},
                    {"id": "s11_p", "bbox": [48, 139, 485, 194], "src": "Diese Demo-Werknorm...", "tgt": "本演示企业标准适用于轴类及轴承销类零件（凡技术图纸引用本标准时均须执行）。", "highlight": True, "font_pt": 9.2},
                    {"id": "s12_h", "bbox": [48, 202, 485, 221], "src": "1.2 Zweck", "tgt": "1.2 目的", "role": "heading", "font_pt": 10.5},
                    {"id": "s12_p", "bbox": [48, 222, 485, 272], "src": "Festlegung der zulässigen...", "tgt": "规定允许采用的中心孔形式，以及初加工和检验用的最大加工与基准参数。", "font_pt": 9.2},
                    {"id": "sec21", "bbox": [48, 284, 485, 306], "src": "2.1 Form", "tgt": "2.1 结构形式 — 表 1", "role": "heading", "font_pt": 10.0},
                    # 表 1 顶上纯文字栏标题与图底注释直接原位翻中文！
                    {"id": "t1_c1", "bbox": [62, 317, 345, 333], "src": "Form E (erhaben / raised)", "tgt": "E 型（凸起式）", "role": "caption", "align": "left", "font_pt": 9.2},
                    {"id": "t1_c2", "bbox": [375, 317, 635, 333], "src": "Form V (vertieft / sunk)", "tgt": "V 型（沉孔式）", "role": "caption", "align": "center", "font_pt": 9.2},
                    {"id": "t1_c3", "bbox": [690, 317, 938, 333], "src": "Form D (ISO 6411-A)", "tgt": "D 型（ISO 6411-A）", "role": "caption", "align": "right", "font_pt": 9.2},
                    {"id": "t1_ft", "bbox": [60, 491, 490, 513], "src": "X = Aufnahme für Kontrolle...", "tgt": "X = 检验与初加工定位基准", "role": "caption", "font_pt": 9.2},
                    {"id": "sec22", "bbox": [48, 537, 485, 560], "src": "2.2 Maße", "tgt": "2.2 尺寸规格 — 表 2", "role": "heading", "font_pt": 10.0},
                    # 表 2 纯文字表头格（对应 colgroup 24% / 16% / 24% / 9% / 27%，总宽 900px 从 x=50..950）
                    {"id": "th_d", "bbox": [52, 567, 264, 588], "src": "Nennmaß D / Nominal D", "tgt": "公称直径 D (mm)", "role": "table_header", "font_pt": 8.4},
                    {"id": "th_end", "bbox": [268, 567, 408, 588], "src": "Schaftende / End", "tgt": "轴端", "role": "table_header", "font_pt": 8.4},
                    {"id": "th_fe", "bbox": [412, 567, 624, 588], "src": "Form E (mm)", "tgt": "E 型 (mm)", "role": "table_header", "font_pt": 8.4},
                    {"id": "th_fv", "bbox": [628, 567, 705, 588], "src": "Form V", "tgt": "V 型", "role": "table_header", "font_pt": 8.4},
                    {"id": "th_fd", "bbox": [709, 567, 948, 588], "src": "Form D", "tgt": "D 型", "role": "table_header", "font_pt": 8.4},
                    {"id": "th_des", "bbox": [709, 591, 948, 612], "src": "Bezeichnung / Designation", "tgt": "规格代号", "role": "table_header", "font_pt": 8.4},
                    {"id": "sec3", "bbox": [48, 749, 485, 795], "src": "3 Kennzeichnung...", "tgt": "3 标识标注：简化画法按 DIN ISO 6411 标准执行。", "font_pt": 9.4},
                ],
                "protected_regions": [
                    # 仅锁死三幅工程线条剖面图（不锁上面栏标题和下面图注）与表 2 纯数值行（不锁表头）！
                    {"id": "fig_lines", "kind": "drawing", "bbox": [58, 339, 942, 490], "label": "工程线条"},
                    {"id": "tbl_nums", "kind": "dense_table", "bbox": [50, 614, 950, 728], "label": "数值数据区"},
                ],
                "page_notes": [
                    {"tgt": "图内压线词汇极简补充：Bezug = 定位基准（其余表头、图注与正文均已直接原位替换为中文，数值区像素零改动）。"},
                ],
            }],
        }, ensure_ascii=False), encoding="utf-8")
        pres_res = rpl.render_preserve_layout(src_png, pres_spec, t / "out_preserve.pdf", mode="inline-footer", theme="slate")

        # 2) 模式 B & C：无损裁图（精准框住表 1 与表 2，零切到邻块）+ 图文双语 & 纯中文重排
        cv.crop_visual_regions(src_png, [
            {"id": "fig_t1", "kind": "drawing", "page": 1, "bbox": [48, 310, 952, 517], "units": "norm1000"},
            {"id": "tbl_t2", "kind": "dense_table", "page": 1, "bbox": [48, 564, 952, 726], "units": "norm1000"},
        ], t / "assets")
        bidoc_p = t / "bilingual_doc.json"
        bidoc_p.write_text(json.dumps({
            "schema": "bilingual_document_v1",
            "title_tgt": "中心孔与定位基准制造规范（DEMO-NORM 64）",
            "title_src": "Centering Hole & Support Manufacturing Directive",
            "subtitle": "DEMO-NORM 64: 2026-03（虚构选型预览案例）",
            "source_file": "demo_scan_p1.png", "source_lang": "de/en", "target_lang": "zh",
            "blocks": [
                {"type": "heading", "level": 1, "src": "1. Scope & Purpose", "tgt": "1. 适用范围与目的"},
                {"type": "callout", "tone": "warn", "title_tgt": "1.1 适用范围（修订高亮）", "title_src": "Scope of Application",
                 "src": "This demo company standard applies to shafts and bearing pins whenever referenced in technical drawings.",
                 "tgt": "本演示企业标准适用于轴类及轴承销类零件（凡技术图纸引用本标准时均须执行）。"},
                {"type": "paragraph",
                 "src": "1.2 Purpose: Defines permissible centering forms and machining parameters for initial machining.",
                 "tgt": "1.2 目的：规定允许采用的中心孔形式，以及初加工和检验用的最大加工与基准参数。"},
                {"type": "drawing", "asset_id": "fig_t1", "max_width": "84%",
                 "caption_src": "Table 1 Centering Forms E / V / D",
                 "caption_tgt": "2.1 表 1 中心孔结构形式工程图（原件无损裁切）",
                 "callouts": [
                     {"label": "E / V", "src": "raised / sunk", "tgt": "凸起式 / 沉孔式中心孔"},
                     {"label": "X", "src": "Support for control", "tgt": "检验与初加工定位基准"},
                 ]},
                {"type": "dense_table", "asset_id": "tbl_t2", "max_width": "92%",
                 "caption_src": "Table 2 Nominal Dimensions & Tolerances",
                 "caption_tgt": "2.2 表 2 尺寸与公差数值矩阵（原表无损裁图）",
                 "headers_guide": [
                     {"col": "Nennmaß D", "src": "Nominal D", "tgt": "公称直径 D", "unit": "mm"},
                     {"col": "Schaftende", "src": "End of shaft", "tgt": "轴端最大圆角 r_max", "unit": "mm"},
                     {"col": "Form E/V/D", "src": "Designation", "tgt": "各形式尺寸 d1/d2/T 及标准代号"},
                 ]},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        bi_res = rbd.render_bilingual_document(bidoc_p, t / "out_bilingual.pdf", assets_path=t / "assets/assets_manifest.json", layout="stacked", include_toc=False)
        mono_res = rbd.render_bilingual_document(bidoc_p, t / "out_mono.pdf", assets_path=t / "assets/assets_manifest.json", layout="monolingual", include_toc=False)

        board = build_comparison_board(
            [
                {"badge": "样式 1 · 速度与效率最高", "name": "左原图 + 右中文对开模式", "accent": "card-spread", "image": spread_res["preview_png"],
                 "accuracy": "★★★★★", "speed": "★★★★★", "efficiency": "★★★★★", "layout_fidelity": "★★★★★",
                 "best_for": "大批量扫描件（如几百份标准）、底色发灰/歪斜件、严格一页对一页速查",
                 "pros": ["左页完整原件像素一刀不动，零贴膏药、零遮挡、零数字风险", "无需精调每个原位框坐标，批量流水线速度与稳定性最高"]},
                {"badge": "样式 2 · 单页最像原件", "name": "原版式保护模式（表头图注原位直译 + 仅锁数值区）", "accent": "card-preserve", "image": pres_res["preview_png"],
                 "accuracy": "★★★★★", "speed": "★★★★☆", "efficiency": "★★★★☆", "layout_fidelity": "★★★★★",
                 "best_for": "白底干净扫描规范，想一眼在原位看懂表头图注、几乎不挂页底解释",
                 "pros": ["正文、图表栏标题、图注与纯文字表头直接原位换矢量中文", "仅锁死数值行与工程线条区像素不动，极少压线词才页底简注"]},
                {"badge": "样式 3 · 精读双语校对", "name": "图文双语重排版（上下双语）", "accent": "card-bilingual", "image": bi_res["preview_png"],
                 "accuracy": "★★★★★", "speed": "★★★☆☆", "efficiency": "★★★☆☆", "layout_fidelity": "★★★☆☆",
                 "best_for": "研发/质量精读、中英逐段严审、发给客户或长期归档",
                 "pros": ["正文重排字迹最清晰可搜索，彻底摆脱扫描底纹", "工程图与密集数值表无损裁切原位嵌入 + 双语表头导读"]},
                {"badge": "样式 4 · 清爽纯中文扫读", "name": "图文重排版（纯中文）", "accent": "card-mono", "image": mono_res["preview_png"],
                 "accuracy": "★★★★★", "speed": "★★★☆☆", "efficiency": "★★★☆☆", "layout_fidelity": "★★★★☆",
                 "best_for": "一线工程师/车间快速看懂中文，总页数接近原件",
                 "pros": ["只保留清爽中文正文，字大省眼、阅读速度最快", "工程图与密集数值表仍保原图零改错 + 中文表头导读"]},
            ],
            out_dir / "mode_comparison_preview.html",
            out_dir / "mode_comparison_preview.png",
            source_image=src_png,
        )
        return board


def main() -> int:
    ap = argparse.ArgumentParser(description="生成多样式翻译选型对比预览（HTML + 对比大图）")
    ap.add_argument("--build-builtin-demo", action="store_true"); ap.add_argument("--compare", action="store_true")
    ap.add_argument("--spec"); ap.add_argument("--out-dir", required=True)
    a = ap.parse_args(); out_dir = Path(a.out_dir)
    if a.build_builtin_demo:
        print(json.dumps(build_builtin_demo(out_dir), ensure_ascii=False, indent=2)); return 0
    if a.compare and a.spec:
        cfg = json.loads(Path(a.spec).read_text(encoding="utf-8"))
        src_img = Path(cfg["source_image"]) if cfg.get("source_image") else None
        res = build_comparison_board(
            cfg["items"], out_dir / "mode_comparison_preview.html", out_dir / "mode_comparison_preview.png",
            source_image=src_img, title=cfg.get("title") or "翻译样式对比预览（请确认选用哪种）",
            subtitle=cfg.get("subtitle") or "请放大对比后再决定整份/批量翻译方案。",
        )
        print(json.dumps(res, ensure_ascii=False, indent=2)); return 0
    ap.error("请指定 --build-builtin-demo 或 --compare --spec <json>"); return 2


if __name__ == "__main__":
    sys.exit(main())
