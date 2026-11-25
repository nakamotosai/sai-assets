# Hallmark Material Themes Pack (12 Extracted Themes · MIT)

> 来源仓：`Nutlope/hallmark`（`MIT License`，见同目录 `LICENSE-MIT.txt`）
> 提取日期：2026-11-24 · 单向静态规则与 OKLCH 材质配方提取（未安装原仓 Hook 或运行时）

## 12 套精选高区别度材质主题索引

| Slug | 名称 | 流派 (`genre`) | 底色 (`paper`) | 标题字体 (`display`) | 强调色 (`accent`) | 核心材质与适用场景 | 文件 |
|---|---|---|---|---|---|---|---|
| `atelier` | Atelier | `editorial` | light L94.5 H76 | roman-serif (`Sentient`) | cool H248 | 暖灰石灰纸 + 压印棉卡 + 冷板岩点缀；适合设计画册、器物、展陈与 boutique 品牌 | `atelier.md` |
| `cobalt` | Cobalt | `modern-minimal` | light L98.5 H250 | grotesk-sans (`Familjen Grotesk`) | cool H256 | 冷白纸 + 蓝灰细线 + 8x16 ASCII 场 + 钴蓝信号；适合 API/SDK/DevTools 与技术文档 | `cobalt.md` |
| `darkroom` | Darkroom | `atmospheric` | dark L12.5 H55 | display-condensed (`Sofia Sans Extra Condensed`) | chromatic-amber H58 | 暖相纸黑 + 细颗粒 + 零圆角 + 琥珀安全灯；适合摄影集、胶片档案、暗房与影像作品 | `darkroom.md` |
| `dusk` | Dusk | `modern-minimal` | dark L17.5 H268 | grotesk-sans (`Wix Madefor Display`) | cool H274 | 暮色石板底 + 烟熏玻璃顶光边 + 骨白井；适合金融账本、清结算、企业级后台与分析 | `dusk.md` |
| `furrow` | Furrow | `modern-minimal` | light L96 H85 | grotesk-sans (`Red Hat Display`) | warm H40 | 牛皮勘测纸 + 等高线测绘图 + 模压 6px 键；适合农业、户外巡检、现场作业与工单记录 | `furrow.md` |
| `hedgerow` | Hedgerow | `editorial` | dark L24 H158 | high-contrast-serif (`Prata`) | chromatic-green H118 | 深叶绿纸 + 奶油墨 + 低调真彩摄影 + 黄绿点缀；适合植物志、精酿/蒸馏、自然徒步指南 | `hedgerow.md` |
| `kiln` | Kiln | `atmospheric` | dark L13 H40 | high-contrast-serif (`Boska`) | warm H45 | 近黑窑壁底 + 奶油字 + 烟熏凹井 + 窑温热阶；适合硬件传感、陶瓷窑工、温度监控面板 | `kiln.md` |
| `newsprint` | Newsprint | `editorial` | light L94 H92 | slab-serif (`Zilla Slab`) | warm H32 | 淡新闻纸 + 报栏双细线 + 干砖红信号；适合长文专栏、通讯社、深度评论与报纸型排版 | `newsprint.md` |
| `refract` | Refract | `atmospheric` | light L98.2 H95 | grotesk-sans (`Funnel Display`) | cool H232 | 日光白灰泥 + 水波焦散/棱镜色散 + 泳池深蓝墨；适合光学、护肤防晒、建筑空间与水疗 | `refract.md` |
| `riso` | Riso | `editorial` | light L97 H90 | grotesk-heavy (`Cabinet Grotesk`) | chromatic-pink H356 | 孔版双色套印（无纯黑：中蓝鼓文字+荧光粉鼓填充）；适合独立出版、艺术展讯、海报错版风 | `riso.md` |
| `studio` | Studio | `editorial` | light L97.2 H215 | roman-serif (`Hedvig Letters Serif`) | warm H52 | 冷白打样纸 + 墨点网格 + 裁切角线 + 镉橙标尺；适合品牌设计室、创意总监作品集 | `studio.md` |
| `vantage` | Vantage | `modern-minimal` | dark L13.5 H235 | grotesk-sans (`Geologica`) | chromatic-lime H126 | 蓝黑测绘底 + 实时点云扫光 + 角标细框 + 荧光绿探测信号；适合 LiDAR/机器人/无人机/孪生体 | `vantage.md` |

## 复用方式

- **网页前端（`sai-web`）**：在 `§1.8 三方向门` 中按题材挑选 2–3 套异质方向（确保 `paper` 明暗/色温与 `display` 字族互补不撞车），直接取用各 `.md` 中 `## Tokens` 的 OKLCH token、字体搭配、表面纹理（`feTurbulence`）与 `## Do-nots`。
- **生图海报 / 视频封面（`sai-image` / `sai-video`）**：提取每套主题的 `material`、`photo:` 调色指令与 OKLCH 前景/背景/强调色板作为海报/封面/代码渲染（`vibe_engine`）配色底板；暗底主题配合 `sai-video/references/copy-style-guide.md` 减字重 50 档防发光粘连。
