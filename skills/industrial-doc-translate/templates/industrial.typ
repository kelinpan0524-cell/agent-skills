#let data = json(sys.inputs.data)

#let theme_name = data.at("theme", default: "slate")
#let layout_name = data.at("layout", default: "side-by-side")
#let is_landscape = (layout_name == "side-by-side")

#let accent = if theme_name == "industrial-red" {
  rgb("#c8102e")
} else if theme_name == "mono" {
  rgb("#18181b")
} else {
  rgb("#1d4ed8")
}
#let hdr_bg = if theme_name == "slate" { rgb("#0f172a") } else { rgb("#18181b") }
#let surface = rgb("#f8fafc")
#let line_col = rgb("#cbd5e1")
#let muted = rgb("#475569")

#set document(title: data.at("title", default: "Industrial Technical Document"))
#set page(
  paper: "a4",
  flipped: is_landscape,
  margin: (top: 15mm, bottom: 16mm, left: 12mm, right: 12mm),
  header: context [
    #set text(size: 7.5pt, fill: muted)
    #grid(
      columns: (1fr, auto),
      [#data.at("title", default: "")],
      [#data.at("meta_short", default: "")],
    )
    #v(-4pt)
    #line(length: 100%, stroke: 0.4pt + line_col)
  ],
  footer: context [
    #line(length: 100%, stroke: 0.4pt + line_col)
    #v(-4pt)
    #set text(size: 7.5pt, fill: muted)
    #grid(
      columns: (1fr, auto),
      [#data.at("coverage_line", default: "")],
      [Page #counter(page).display("1 / 1", both: true)],
    )
  ],
)

// 5 官方支持语种 (zh / en / de / es / ru) 全 LTR 比例字体栈 + 工程符号支持
#set text(
  font: ("Arial", "Arial Unicode MS", "DejaVu Sans", "Hiragino Sans GB", "Heiti SC", "PingFang SC", "Noto Sans CJK SC"),
  size: 9pt,
  fill: rgb("#0f172a"),
  hyphenate: true,
)
#set par(leading: 0.65em)

#let render_text(it) = {
  if it.at("cov_kind", default: "") == "failed" {
    text(fill: rgb("#991b1b"), weight: "bold")[#it.tgt_text]
  } else {
    [#it.tgt_text]
  }
}

#let badge(st) = {
  let bg = if st == "done" {
    rgb("#dcfce7")
  } else if st == "preserved" {
    rgb("#e2e8f0")
  } else if st == "failed" {
    rgb("#fee2e2")
  } else {
    rgb("#fef3c7")
  }
  let fg = if st == "done" {
    rgb("#166534")
  } else if st == "preserved" {
    rgb("#334155")
  } else if st == "failed" {
    rgb("#991b1b")
  } else {
    rgb("#92400e")
  }
  box(fill: bg, inset: (x: 4pt, y: 2pt), radius: 2pt, text(size: 7pt, weight: "bold", fill: fg)[#st])
}

#block(
  width: 100%,
  fill: surface,
  stroke: (top: 3pt + accent, bottom: 0.7pt + line_col, rest: none),
  inset: (x: 10pt, y: 9pt),
)[
  #text(size: 14pt, weight: "bold")[#data.at("title", default: "Industrial Technical Document")]
  #v(3pt)
  #text(size: 8pt, fill: muted)[#data.at("meta_line", default: "")]
]

#v(4pt)
#let sections = data.at("sections", default: ())

#if sections.len() > 1 [
  #outline(title: text(size: 9.5pt, weight: "bold")[Contents / 目录], depth: 1, indent: 1em)
  #v(4pt)
]

#for sec in sections [
  #heading(level: 1, outlined: true)[#text(size: 10pt, fill: hdr_bg)[#sec.at("name", default: "Section")]]
  #v(2pt)
  #let items = sec.at("items", default: ())
  #if layout_name == "side-by-side" [
    #table(
      columns: (24pt, 82pt, 1fr, 1fr, 74pt),
      inset: 5pt,
      stroke: 0.5pt + line_col,
      fill: (_, y) => if y == 0 { hdr_bg } else if calc.odd(y) { white } else { surface },
      table.header(repeat: true)[
        #text(fill: white, weight: "bold", size: 8pt)[\#]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Locator]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Source / 原文]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Target / 译文]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Status]
      ],
      ..items.map(it => (
        text(size: 7.5pt, fill: muted)[#str(it.idx)],
        text(size: 7.2pt, fill: muted)[#it.locator],
        [#it.src_text],
        render_text(it),
        [#badge(it.status)#if it.at("note", default: "") != "" [\ #text(size: 6.6pt, fill: if it.status == "failed" { rgb("#991b1b") } else { rgb("#92400e") })[#it.note.replace("_", "_\u{200b}")]]],
      )).flatten(),
    )
  ] else if layout_name == "stacked" [
    #table(
      columns: (24pt, 86pt, 1fr, 72pt),
      inset: 5pt,
      stroke: 0.5pt + line_col,
      fill: (_, y) => if y == 0 { hdr_bg } else if calc.odd(y) { white } else { surface },
      table.header(repeat: true)[
        #text(fill: white, weight: "bold", size: 8pt)[\#]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Locator]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Source / Target]
      ][
        #text(fill: white, weight: "bold", size: 8pt)[Status]
      ],
      ..items.map(it => (
        text(size: 7.5pt, fill: muted)[#str(it.idx)],
        text(size: 7.2pt, fill: muted)[#it.locator],
        [
          #text(size: 8pt, fill: muted)[#it.src_text]
          #v(2pt)
          #line(length: 100%, stroke: (paint: line_col, thickness: 0.4pt, dash: "dashed"))
          #v(2pt)
          #render_text(it)
        ],
        [#badge(it.status)#if it.at("note", default: "") != "" [\ #text(size: 6.6pt, fill: if it.status == "failed" { rgb("#991b1b") } else { rgb("#92400e") })[#it.note.replace("_", "_\u{200b}")]]],
      )).flatten(),
    )
  ] else [
    #for it in items [
      #block(
        width: 100%,
        breakable: false,
        fill: if it.status == "failed" { rgb("#fef2f2") } else if it.status == "preserved" { surface } else { white },
        stroke: (left: 2.5pt + if it.status == "failed" { rgb("#dc2626") } else if it.status == "preserved" { rgb("#64748b") } else { accent }, rest: 0.5pt + line_col),
        inset: (x: 8pt, y: 6pt),
        below: 5pt,
      )[
        #grid(
          columns: (1fr, auto),
          text(size: 7.2pt, fill: muted)[#it.locator],
          badge(it.status),
        )
        #v(2pt)
        #render_text(it)
      ]
    ]
  ]
]
