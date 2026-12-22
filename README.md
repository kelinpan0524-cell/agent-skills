# agent-skills

我的 AI 助手技能仓库，一个仓库管所有技能，按需装、按需更。

每个技能都是「短入口 + 按需加载的参考 + 可直接跑的脚本」，符合渐进式披露：`SKILL.md` 只讲什么时候用、按什么顺序做、哪些不能做，细节拆进 `references/`。

## 里面有什么

| 技能 | 干什么 | 会不会改东西 |
| --- | --- | --- |
| `contract-redact` | 中文合同本地脱敏，换代号给 AI 审，或掩码对外发 | 只处理你给的副本 |
| `industrial-doc-translate` | 制造业与汽配细分行业多格式翻译（电子件默认原件直翻；扫描件/双语版提供原版式保护与图文重排双模式及可视化对比预览选型） | 只写新输出目录，不动原件 |
| `server-audit` | 只读审查单台或多台 Linux 服务器的安全面，出分级报告 | 不改，只读 |
| `server-harden` | 按报告逐项改，每步可回滚，改 SSH 前先查公钥并挂 5 分钟自动还原 | 改，可回滚 |
| `tailnet-audit` | Tailscale 内网的谁能摸到谁，并发测出可达性矩阵 | 不改，只读 |
| `100x-optimization-review` | 「许愿式 100 倍优化」评审：从第一性原理找真实极限，先出有依据、有收益评估、有最小验证的方案 | 不改，只出方案 |
| `cognitive-blindspot-daily` | 每天一课的认知盲区学习：按最近发展区（ZPD）选题，先案例后原理，再出题按回答调难度 | 不改，只读 |

## 装

```bash
git clone git@github.com:kelinpan0524-cell/agent-skills.git
cd agent-skills

./install.sh --list                            # 看有哪些
./install.sh contract-redact                   # 只装一个（默认软链到 ~/.hermes/skills）
./install.sh --all                             # 全装
./install.sh --target ~/.agents/skills --all   # 装到通用目录（Codex/Claude/Kimi/Cursor）
./install.sh --all-targets --all               # 一次装进本机已有的常见助手目录
```

用软链装：以后在这个仓库里改技能，本机立刻生效，不会出现「仓库一份、本机一份」两套。升级已有实目录时，旧目录会备份到技能目录外的 `.skills-backups/`，不会污染助手扫描列表。

只想要某几个技能的文件、不想整仓 clone：

```bash
git clone --filter=blob:none --sparse git@github.com:kelinpan0524-cell/agent-skills.git
cd agent-skills
git sparse-checkout set skills/contract-redact skills/tailnet-audit
```

## 更

```bash
git pull                            # 全量更新（都是纯文本，秒完）
./install.sh --all                  # 软链是活的，通常只有新增技能时才要重跑
```

要「只更新某个技能」其实不用特意做——一个技能就几百 KB，全量 `git pull` 比手工挑快。真正值得挑的是**装哪些**，那由 `install.sh` 决定。

## 自检

```bash
bash tests/smoke.sh          # 文档规范 + 注册表对齐 + 脚本语法 + 离线模拟测试 + 脱敏卫生扫描
```

`tests/check_skill.py` 会检查：frontmatter 六个字段齐不齐、`description` 有没有超长、`SKILL.md` 有没有超 200 行、正文里的相对链接（文档/脚本/样例）能不能打开、有没有漏写本机绝对路径。

## 约定

- 一个技能一个目录，目录名 = `name` 字段。
- `SKILL.md` 不超过 200 行；超了就把细节挪进 `references/`；脚本示例统一写 `"$SKILL_DIR/scripts/..."` 以便跨工作区调用。
- 脚本要么只读，要么每步都能回滚；会改东西的技能必须在 `SKILL.md` 里写清回滚方法。
- 不放真实密钥、客户名单、真实 IP、内网地址或本机绝对路径；这些走各自的私有配置。

## 许可

MIT。
