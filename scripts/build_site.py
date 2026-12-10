#!/usr/bin/env python3
"""Build dist/ — sai-assets 展示站(Cloudflare Pages)。

唯一入口是 `packs/*/pack.json`:新增/修改一个包目录,重跑本脚本,站点自动收录。
产出(全部写进 dist/,仓里不提交):
  index.html              目录:搜索 / 类目筛选 / 每个包一张活预览卡
  p/<id>/index.html       包详情:大预览 + 元数据 + 代码页签 + 安装方式
  p/<id>/demo/<slug>/     子 demo 详情(bg-fx effects / three-fx effects)
  packs/**                原样拷贝(iframe 预览的真实目标)
  downloads/<id>.zip      确定性 zip(固定 mtime,重复构建字节一致)
  assets/…                站点外壳 + 由 ouuut-editorial 包拷来的 token/排版层
  catalog.json / app.json / sitemap.xml / robots.txt / llms.txt / llms-full.txt / _headers / 404.html

用法:python scripts/build_site.py [--out dist]
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSET_VER = ""        # build() 里按外壳文件内容算,写进 URL 的 ?v=,避免部署后用户拿旧 JS
FAVICON_VER = ""      # favicon.svg 自身文件 sha256[:8],供 seogeo 图标哈希一致性校验
PACKS = ROOT / "packs"
SHELL = ROOT / "site"
THUMBS = SHELL / "thumbs"          # 列表缩略图(离线截 + 入库,见 scripts/make_thumbs.mjs)
REPO = "nakamotosai/sai-assets"
SITE = "https://assets.ouuut.com"
RAW = f"https://raw.githubusercontent.com/{REPO}/main/"
CDN = f"https://cdn.jsdelivr.net/gh/{REPO}@pack"
CDN_MAIN = f"https://cdn.jsdelivr.net/gh/{REPO}@main"  # 未打 tag 的包跟随 main
GH = f"https://github.com/{REPO}"
BING_SITE_AUTH = "EBD908FD19830478E2AEF72586972E86"
INDEXNOW_KEY = "e5a2c7d9f6b81345a729e103c5d7f91b"

CAT_ORDER = ["themes", "sites", "fonts", "web-fx", "web-ui", "fx-engines", "references", "video-motion"]
CAT_TITLE = {
    "sites": "线上作品(用库内资产建成)",
    "themes": "主题 · 配色与字体",
    "fonts": "排版配方",
    "web-fx": "网页动效",
    "web-ui": "UI 组件",
    "fx-engines": "动效引擎 / 底座",
    "references": "外部参考观测",
    "video-motion": "视频动效(索引)",
}
# 卡片/详情用的类目短标签(导航 chip)
CAT_CHIP = {
    "sites": "作品",
    "themes": "主题",
    "fonts": "排版",
    "web-fx": "动效",
    "web-ui": "组件",
    "fx-engines": "引擎",
    "references": "参考",
    "video-motion": "视频",
}
CAT_HUE = {
    "sites": "1",
    "themes": "3",
    "fonts": "2",
    "web-fx": "4",
    "web-ui": "5",
    "fx-engines": "6",
    "references": "2",
    "video-motion": "4",
}
# 这类包内容在本家,仓里只有索引 → 不出 zip 的“下载代码”语义改为外链
INDEX_ONLY = {"video-motion"}

HEAVY_RE = re.compile(r"webgl|WebGLRenderer|THREE\.|getContext\(\s*['\"]webgl", re.I)
CODE_CAP = 64 * 1024
MONO_EXT = {".css", ".js", ".json", ".md", ".html", ".txt", ".py", ".ts", ".svg"}


# ---------------------------------------------------------------- 基础工具
def esc(s: object) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def md_inline(text: object) -> str:
    """包内文案允许 **粗体**:转义后再把成对星号变 <strong>。"""
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc(text))


def ld(obj: dict) -> str:
    """JSON-LD script 标签(避开 f-string 里嵌字典的花括号)。"""
    return '<script type="application/ld+json">' + json.dumps(obj, ensure_ascii=False) + "</script>\n"


def stamp() -> str:
    """确定性时间戳:取 HEAD 提交日期(CI 重建才能与提交一致;无 git 则用今天)。"""
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%cs"], cwd=ROOT,
                             capture_output=True, text=True, timeout=10)
        s = out.stdout.strip()
        if len(s) == 10:
            return s
    except Exception:
        pass
    import datetime as dt
    return dt.date.today().isoformat()


def read_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def is_heavy(text: str) -> bool:
    return bool(HEAVY_RE.search(text))


def swatches(pack_dir: Path) -> list[str]:
    """从 tokens 里抽 ≤8 个色值,给无预览的包做降级卡。"""
    colors: list[str] = []
    abs_path = pack_dir / "tokens" / "absolute.json"
    if abs_path.is_file():
        data = read_json(abs_path)
        for key in ("colors", "neutrals", "palettes"):
            block = data.get(key)
            if isinstance(block, dict):
                stack = list(block.values())
                while stack:
                    v = stack.pop(0)
                    if isinstance(v, str) and v.startswith("#"):
                        colors.append(v)
                    elif isinstance(v, dict):
                        stack.extend(v.values())
    sem = pack_dir / "tokens" / "semantic"
    if sem.is_dir():
        for f in sorted(sem.glob("*.json")):
            data = read_json(f)
            for key in ("bg", "surface", "ink", "accent"):
                v = (data.get("colors") or {}).get(key)
                if isinstance(v, str) and v.startswith("#"):
                    colors.append(v)
    seen, uniq = set(), []
    for c in colors:
        if c.lower() not in seen:
            seen.add(c.lower())
            uniq.append(c)
    return uniq[:8]


def demo_pages(pack_dir: Path) -> list[dict]:
    """包内子 demo:effects/*/index.html 与 demos/*/index.html。"""
    out: list[dict] = []
    for sub in ("effects", "demos", "examples"):
        base = pack_dir / sub
        if not base.is_dir():
            continue
        for page in sorted(base.glob("*/index.html")):
            text = page.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
            label = (m.group(1).strip() if m else page.parent.name)
            if len(label) > 60:
                label = page.parent.name
            out.append({
                "slug": f"{sub}-{page.parent.name}",
                "label": label or page.parent.name,
                "path": page.relative_to(pack_dir).as_posix(),
                "heavy": is_heavy(text),
            })
    return out


def code_files(pack: dict, pack_dir: Path) -> list[dict]:
    """详情页代码页签:小文件内嵌,大文件只给链接。"""
    picks: list[str] = ["pack.json"]
    files = pack.get("files") or {}
    picks += list(files.get("css") or [])
    picks += list(files.get("tokens") or [])
    for key in ("usage",):
        if files.get(key):
            picks.append(files[key])
    if pack.get("entry"):
        picks.append(pack["entry"])
    seen, out = set(), []
    for rel in picks:
        if not rel or rel in seen:
            continue
        seen.add(rel)
        p = pack_dir / rel
        if not p.is_file() or p.suffix.lower() not in MONO_EXT:
            continue
        size = p.stat().st_size
        if size > CODE_CAP:
            out.append({"label": rel, "rel": rel, "too_big": True, "size": size})
            continue
        out.append({"label": rel, "rel": rel, "text": p.read_text(encoding="utf-8", errors="replace")})
    return out


# ---------------------------------------------------------------- 数据装载
SEC_RE = re.compile(r"<section[^>]*\sid=\"([A-Za-z0-9_-]+)\"[^>]*>(.*?)</section>", re.S)
H_RE = re.compile(r"<h[1-3][^>]*>(.*?)</h[1-3]>", re.S)
TAG_RE = re.compile(r"<[^>]+>")


def preview_sections(text: str) -> list[dict]:
    """从预览页抽段:取每个 <section id="x"> 里的第一个标题当标签。

    失败了不装:没有 <section id=...> 的包就是「整页」一项,combobox 会禁用。
    """
    out = []
    for m in SEC_RE.finditer(text or ""):
        sid, body = m.group(1), m.group(2)
        h = H_RE.search(body)
        label = " ".join(TAG_RE.sub(" ", h.group(1)).split())[:34] if h else ""
        out.append({"id": sid, "label": label or sid})
    seen = set()
    return [s for s in out if not (s["id"] in seen or seen.add(s["id"]))]


def pack_modes(pd: Path) -> str:
    """深浅:看 tokens/semantic/*.json 的档名。双档 → dual,单档 → dark/light,没有 → ''。"""
    sem = pd / "tokens" / "semantic"
    if not sem.is_dir():
        return ""
    names = [f.stem.lower() for f in sorted(sem.glob("*.json"))]
    dark = [n for n in names if "dark" in n or "charcoal" in n]
    light = [n for n in names if "light" in n or "paper" in n]
    if dark and light:
        return "dual"
    if dark:
        return "dark"
    if light:
        return "light"
    return ""


def load_packs() -> list[dict]:
    rows = []
    for path in sorted(PACKS.glob("*/pack.json")):
        pack = read_json(path)
        pd = path.parent
        files = pack.get("files") or {}
        preview = files.get("preview")
        has_preview = bool(preview) and (pd / preview).is_file()
        ptext = (pd / preview).read_text(encoding="utf-8", errors="replace") if has_preview else ""
        demos = demo_pages(pd)
        nfiles = sum(1 for f in pd.rglob("*") if f.is_file())
        nbytes = sum(f.stat().st_size for f in pd.rglob("*") if f.is_file())
        rows.append({
            "dir": pd,
            "pack": pack,
            "id": pack["id"],
            "title": pack.get("title", pack["id"]),
            "category": pack.get("category", "themes"),
            "version": pack.get("version", "0.0.0"),
            "license": pack.get("license", "—"),
            "when": pack.get("when", ""),
            "not_for": pack.get("not_for", ""),
            "tags": pack.get("tags") or [],
            "one_liner": pack.get("one_liner", ""),
            "external": bool(pack.get("external")) or pack["id"] in INDEX_ONLY,
            "preview_url": pack.get("preview_url"),
            "canonical_home": pack.get("canonical_home"),
            "attribution": pack.get("attribution") or [],
            "verified": pack.get("verified") or {},
            "origin": pack.get("origin") or {},
            "entry": pack.get("entry", "SKILL.md"),
            "preview": preview if has_preview else None,
            "heavy": is_heavy(ptext) if has_preview else False,
            "demos": demos,
            "files_n": nfiles,
            "kb": round(nbytes / 1024),
            "swatches": swatches(pd),
            "code": code_files(pack, pd),
            "sections": preview_sections(ptext),
            "modes": pack_modes(pd),
            "thumb": (f"assets/thumbs/{pack['id']}.webp"
                      if (THUMBS / f"{pack['id']}.webp").is_file() else None),
        })
    return rows


def surfaces(row: dict) -> int:
    """可看面数:预览 1 + 子 demo n。"""
    return (1 if row["preview"] else 0) + len(row["demos"])


# ---------------------------------------------------------------- 片段渲染
THEME_ICON = (
    '<svg class="theme-icon" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">'
    '<g class="icon-sun" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linecap="round">'
    '<circle cx="8" cy="8" r="3"/><path d="M8 1v2M8 13v2M1 8h2M13 8h2M3 3l1.5 1.5M11.5 11.5 13 13M13 3l-1.5 1.5M4.5 11.5 3 13"/></g>'
    '<path class="icon-moon" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round" '
    'd="M13 9.7A5.5 5.5 0 0 1 6.3 3a5.5 5.5 0 1 0 6.7 6.7Z"/></svg>'
)

LOCKUP_SVG = (
    '<svg class="wm-lockup" aria-hidden="true" focusable="false" xmlns="http://www.w3.org/2000/svg" '
    'viewBox="14.2 -547.9 6324.8 577.6" fill="currentColor">'
    '<path class="g-pre" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M271.97 -208.01Q220.7 -205.08 194.82 -196.78Q187.99 -194.82 170.9 -188.96Q119.14 -171.39 119.14 -111.82Q119.14 -47.85 183.11 -47.85Q201.66 -47.85 228.03 -57.13Q241.21 -62.01 267.09 -75.2Q271.97 -78.61 271.97 -81.05V-208.01ZM278.81 -43.95Q215.82 14.16 142.09 14.16Q65.43 14.16 38.57 -48.83Q29.79 -69.34 29.79 -92.77Q29.79 -175.29 113.77 -213.87Q139.16 -225.59 165.53 -230.96Q224.12 -243.16 271.97 -247.07V-324.22Q271.97 -401.86 195.8 -401.86Q152.34 -401.86 120.12 -386.23Q117.19 -383.79 115.23 -377.93L101.07 -304.2Q101.07 -299.8 96.19 -299.8H64.94Q60.06 -299.8 60.06 -304.2V-415.04Q60.06 -417.97 64.94 -419.92Q144.04 -448.24 214.84 -448.24Q314.94 -448.24 344.73 -388.18Q355.96 -365.72 355.96 -331.05V-61.04Q355.96 -57.13 359.86 -55.18L422.85 -37.11Q427.73 -34.18 428.22 -32.23V-15.14Q426.27 -9.77 423.83 -9.77L291.99 7.81Q287.11 7.81 287.11 2.93L278.81 -43.95Z"/>'
    '<path class="g-pre" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M662.89 -308.11Q658.01 -309.57 658.01 -312.01L641.89 -390.14Q641.89 -394.04 637.99 -396Q613.57 -407.23 582.81 -407.23Q530.08 -407.23 510.06 -371.58Q502.73 -358.4 502.73 -342.77Q502.73 -297.36 575 -268.07L616.99 -250.98Q726.86 -206.05 726.86 -128.91Q726.86 -62.01 671.19 -21.97Q621.39 14.16 552.05 14.16Q501.76 14.16 433.89 -8.79Q429 -9.77 429 -14.16V-129.88Q429 -133.79 433.89 -133.79H464.65Q470.02 -133.79 470.02 -129.88L485.64 -49.8Q486.13 -47.85 490.04 -43.95Q524.22 -27.83 560.84 -27.83Q646.78 -27.83 646.78 -100.1Q646.78 -142.58 602.83 -163.57Q595.51 -166.99 575.98 -175.78L531.05 -193.85Q425.1 -236.33 425.1 -318.85Q425.1 -377.44 477.83 -415.53Q523.24 -448.24 586.72 -448.24Q638.48 -448.24 693.65 -430.18Q699.02 -429.2 699.02 -424.8V-312.01Q699.02 -308.11 693.65 -308.11H662.89Z"/>'
    '<path class="g-pre" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M971.78 -308.11Q966.89 -309.57 966.89 -312.01L950.78 -390.14Q950.78 -394.04 946.88 -396Q922.46 -407.23 891.7 -407.23Q838.96 -407.23 818.95 -371.58Q811.62 -358.4 811.62 -342.77Q811.62 -297.36 883.89 -268.07L925.88 -250.98Q1035.74 -206.05 1035.74 -128.91Q1035.74 -62.01 980.08 -21.97Q930.27 14.16 860.94 14.16Q810.64 14.16 742.77 -8.79Q737.89 -9.77 737.89 -14.16V-129.88Q737.89 -133.79 742.77 -133.79H773.54Q778.91 -133.79 778.91 -129.88L794.53 -49.8Q795.02 -47.85 798.93 -43.95Q833.11 -27.83 869.73 -27.83Q955.66 -27.83 955.66 -100.1Q955.66 -142.58 911.72 -163.57Q904.39 -166.99 884.86 -175.78L839.94 -193.85Q733.98 -236.33 733.98 -318.85Q733.98 -377.44 786.72 -415.53Q832.13 -448.24 895.61 -448.24Q947.36 -448.24 1002.54 -430.18Q1007.91 -429.2 1007.91 -424.8V-312.01Q1007.91 -308.11 1002.54 -308.11H971.78Z"/>'
    '<path class="g-pre" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M1243.55 -403.81Q1165.43 -403.81 1142.48 -316.89Q1135.64 -291.02 1133.69 -266.11H1337.79Q1342.19 -403.81 1243.55 -403.81ZM1132.71 -227.05Q1134.67 -145.51 1170.8 -97.17Q1212.3 -41.99 1290.43 -41.99Q1352.93 -41.99 1407.62 -76.17Q1409.57 -78.12 1411.04 -77.15Q1412.01 -75.68 1413.48 -74.22L1427.64 -49.8Q1428.61 -45.41 1424.71 -42.97Q1339.26 14.16 1251.86 14.16Q1154.2 14.16 1098.05 -46.39Q1042.87 -104.98 1042.87 -203.12Q1042.87 -303.71 1096.58 -372.56Q1155.18 -448.24 1252.83 -448.24Q1339.26 -448.24 1384.18 -398.93Q1427.64 -351.07 1427.64 -264.16Q1427.64 -248.54 1425.68 -231.93Q1425.68 -227.05 1420.8 -227.05H1132.71Z"/>'
    '<path class="g-pre" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M1496.78 -378.91Q1496.78 -383.79 1491.41 -383.79H1433.79Q1429.39 -383.79 1429.39 -388.18V-393.07Q1429.39 -396 1432.81 -398.93L1560.74 -527.83Q1565.14 -532.23 1568.55 -532.23H1573.44Q1577.83 -532.23 1577.83 -526.86V-435.06Q1577.83 -430.18 1582.71 -430.18H1715.53Q1720.41 -430.18 1720.41 -424.8V-389.16Q1720.41 -383.79 1715.53 -383.79H1582.71Q1577.83 -383.79 1577.83 -378.91V-112.79Q1577.83 -41.02 1641.8 -41.02Q1688.67 -41.02 1717.48 -64.94Q1719.43 -66.89 1722.36 -66.41Q1724.32 -65.92 1725.78 -64.94L1738.48 -40.04Q1739.45 -35.64 1735.55 -33.2Q1696.97 -7.32 1669.14 1.95Q1632.03 14.16 1593.46 14.16Q1552.44 14.16 1524.61 -11.23Q1496.78 -36.62 1496.78 -77.15V-378.91Z"/>'
    '<path class="g-pre" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M1969.73 -308.11Q1964.84 -309.57 1964.84 -312.01L1948.73 -390.14Q1948.73 -394.04 1944.82 -396Q1920.41 -407.23 1889.65 -407.23Q1836.91 -407.23 1816.89 -371.58Q1809.57 -358.4 1809.57 -342.77Q1809.57 -297.36 1881.84 -268.07L1923.83 -250.98Q2033.69 -206.05 2033.69 -128.91Q2033.69 -62.01 1978.03 -21.97Q1928.22 14.16 1858.89 14.16Q1808.59 14.16 1740.72 -8.79Q1735.84 -9.77 1735.84 -14.16V-129.88Q1735.84 -133.79 1740.72 -133.79H1771.48Q1776.86 -133.79 1776.86 -129.88L1792.48 -49.8Q1792.97 -47.85 1796.88 -43.95Q1831.05 -27.83 1867.68 -27.83Q1953.61 -27.83 1953.61 -100.1Q1953.61 -142.58 1909.67 -163.57Q1902.34 -166.99 1882.81 -175.78L1837.89 -193.85Q1731.93 -236.33 1731.93 -318.85Q1731.93 -377.44 1784.67 -415.53Q1830.08 -448.24 1893.55 -448.24Q1945.31 -448.24 2000.49 -430.18Q2005.86 -429.2 2005.86 -424.8V-312.01Q2005.86 -308.11 2000.49 -308.11H1969.73Z"/>'
    '<path class="g-dot1" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M2133.11 -101.07Q2171.68 -101.07 2186.33 -65.92Q2190.72 -55.18 2190.72 -42.97Q2190.72 -19.53 2173.63 -3.42Q2155.08 14.16 2133.11 14.16Q2109.67 14.16 2092.82 -2.69Q2075.98 -19.53 2075.98 -42.97Q2075.98 -67.38 2092.58 -84.23Q2109.18 -101.07 2133.11 -101.07Z"/>'
    '<path class="g-mark" d="M2411.94 -427.09C2405.91 -424.08 2399.92 -421.06 2394.27 -417.48C2383.89 -410.9 2374.39 -403.63 2364.97 -396C2358.46 -390.73 2353.24 -384.42 2347.35 -378.65C2345.54 -376.88 2343.95 -374.83 2342.36 -372.91C2326.03 -353.1 2312.15 -331 2304.72 -307.13C2299.18 -289.33 2294.57 -270.76 2294.25 -252.2C2294.15 -246.79 2293.89 -241.41 2294.11 -235.99C2294.69 -221.96 2296.52 -207.93 2300.17 -194.27C2301.34 -189.88 2302.36 -185.23 2304.08 -180.98C2306.22 -175.66 2307.63 -170.12 2309.91 -164.83C2320.18 -140.94 2335.1 -118.48 2355.73 -100.64C2381.89 -78.03 2415.12 -62.03 2451.05 -56.65C2466.36 -54.36 2482.14 -52.83 2497.68 -53.57C2503.69 -53.86 2509.68 -53.86 2515.67 -54.45C2530.53 -55.9 2545.31 -58.9 2559.42 -63.31C2560.27 -63.57 2562.77 -64.48 2561.95 -64.14C2561.13 -63.8 2563.63 -64.71 2564.46 -65.01C2569.95 -66.99 2575.76 -68.87 2580.72 -71.8C2584.2 -73.85 2588.13 -75.42 2591.38 -77.8C2599.2 -83.53 2607.46 -89.52 2612.43 -97.61C2614.76 -101.39 2617.43 -104.91 2619.32 -108.93C2622.27 -115.22 2624.13 -121.59 2625.88 -128.22C2627.47 -134.24 2627.75 -140.57 2628.21 -146.72C2629.56 -164.76 2626.31 -182.99 2622.48 -200.66C2619.62 -213.84 2614.88 -226.76 2609.68 -239.34C2608.45 -242.31 2607.2 -245.48 2605.57 -248.29C2601.26 -255.7 2597.71 -263.38 2592.78 -270.51C2586.24 -279.98 2578.9 -288.69 2570.95 -297.22C2566.51 -301.98 2561.17 -306.02 2555.99 -310.1C2520.76 -337.86 2468.93 -344.15 2425.9 -328.43C2418.58 -325.76 2411.66 -322.4 2404.71 -319.07C2431.51 -341.15 2458.99 -362.58 2486.17 -384.28C2490.19 -387.49 2494.09 -390.96 2498.31 -393.96C2507.21 -400.28 2514.69 -408.48 2524.56 -413.66C2527.17 -415.02 2529.98 -415.88 2532.83 -416.74C2533.47 -416.93 2534.76 -417.41 2535.43 -417.34C2536.78 -417.21 2538.47 -417.91 2539.86 -417.94C2544.11 -418.04 2549.19 -418.18 2553.24 -416.77C2556.03 -415.8 2558.94 -415.22 2561.71 -414.13C2582.67 -405.9 2602.16 -395.28 2620.2 -382.68C2641.59 -367.72 2659.32 -348.97 2674.53 -328.93C2676.7 -326.07 2678.32 -322.68 2680.69 -319.98C2681.58 -318.97 2682.22 -317.6 2682.92 -316.47C2693.81 -298.66 2702.79 -279.28 2707.37 -259.3C2711.34 -241.98 2714.44 -223.97 2712.85 -206.24C2712.51 -202.53 2712.4 -198.6 2711.49 -194.96C2709.97 -188.89 2709.18 -182.76 2706.98 -176.82C2704.49 -170.14 2701.73 -163.69 2698.37 -157.32C2691.28 -143.84 2680.97 -132.12 2670.41 -120.75C2658.48 -107.89 2644.84 -96.35 2632.18 -84.08C2609.3 -61.89 2585.08 -40.79 2560.85 -19.81C2557.42 -16.84 2554.11 -13.54 2550.42 -10.85C2543.43 -5.76 2537.24 0.24 2529.7 4.74C2524.69 7.72 2519.84 10.86 2514.53 13.41C2509.25 15.95 2503.91 18.32 2498.39 20.43C2466.39 32.62 2430.63 30 2397.68 22.45C2382.11 18.88 2366.61 13.98 2352.19 7.57C2345.23 4.48 2338.18 1.39 2331.58 -2.3C2317.22 -10.32 2303.79 -19.15 2291.19 -29.29C2263.69 -51.43 2242.67 -79.74 2228.12 -110.12C2216.94 -133.47 2211.12 -158.53 2208.73 -183.79C2203.5 -238.88 2223.64 -294.61 2259.72 -338.91C2267.7 -348.71 2276.85 -357.76 2286.34 -366.38C2290.77 -370.41 2295.43 -374.27 2300.31 -377.86C2306.99 -382.76 2313.63 -388.12 2321.07 -392.1C2328.01 -395.8 2334.52 -400.24 2341.81 -403.43C2353.4 -408.5 2364.68 -414.06 2376.88 -417.92C2388.47 -421.6 2399.87 -424.97 2411.94 -427.09Z"/>'
    '<path class="g-u1" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M3076.16 -42.19Q3004.87 12.74 2926.26 12.74Q2869.13 12.74 2833 -17.14Q2795.4 -47.9 2795.4 -98.88V-339.26Q2795.4 -343.65 2790.52 -343.65L2718.25 -351.12Q2713.37 -351.12 2713.37 -355.52V-376.17Q2713.37 -380.57 2717.28 -380.57L2837.39 -398.58Q2838.86 -399.02 2842.28 -399.46H2871.57Q2876.46 -399.46 2876.46 -395.07V-130.52Q2876.46 -46.58 2970.21 -46.58Q3018.55 -46.58 3069.33 -74.71Q3074.21 -77.34 3074.21 -79.98V-339.26Q3074.21 -343.65 3069.33 -343.65L2997.55 -351.12Q2992.18 -351.12 2992.18 -355.52V-376.17Q2992.18 -380.57 2996.57 -380.57L3116.2 -398.58Q3118.15 -399.02 3122.55 -399.46H3150.38Q3155.26 -399.46 3155.26 -395.07V-43.07Q3155.26 -38.67 3160.15 -38.67L3232.41 -31.64Q3237.3 -31.64 3237.3 -26.81V-6.15Q3237.3 -2.2 3233.39 -1.76L3084.46 7.03Q3080.07 7.47 3079.58 2.64L3076.16 -42.19Z"/>'
    '<path class="g-u2" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M3567.18 -42.19Q3495.89 12.74 3417.28 12.74Q3360.15 12.74 3324.01 -17.14Q3286.42 -47.9 3286.42 -98.88V-339.26Q3286.42 -343.65 3281.53 -343.65L3209.27 -351.12Q3204.39 -351.12 3204.39 -355.52V-376.17Q3204.39 -380.57 3208.29 -380.57L3328.41 -398.58Q3329.87 -399.02 3333.29 -399.46H3362.59Q3367.47 -399.46 3367.47 -395.07V-130.52Q3367.47 -46.58 3461.22 -46.58Q3509.56 -46.58 3560.34 -74.71Q3565.23 -77.34 3565.23 -79.98V-339.26Q3565.23 -343.65 3560.34 -343.65L3488.56 -351.12Q3483.19 -351.12 3483.19 -355.52V-376.17Q3483.19 -380.57 3487.59 -380.57L3607.22 -398.58Q3609.17 -399.02 3613.56 -399.46H3641.4Q3646.28 -399.46 3646.28 -395.07V-43.07Q3646.28 -38.67 3651.16 -38.67L3723.43 -31.64Q3728.31 -31.64 3728.31 -26.81V-6.15Q3728.31 -2.2 3724.4 -1.76L3575.48 7.03Q3571.08 7.47 3570.6 2.64L3567.18 -42.19Z"/>'
    '<path class="g-u3" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M4058.19 -42.19Q3986.9 12.74 3908.29 12.74Q3851.16 12.74 3815.03 -17.14Q3777.43 -47.9 3777.43 -98.88V-339.26Q3777.43 -343.65 3772.55 -343.65L3700.28 -351.12Q3695.4 -351.12 3695.4 -355.52V-376.17Q3695.4 -380.57 3699.31 -380.57L3819.42 -398.58Q3820.89 -399.02 3824.31 -399.46H3853.6Q3858.49 -399.46 3858.49 -395.07V-130.52Q3858.49 -46.58 3952.24 -46.58Q4000.58 -46.58 4051.36 -74.71Q4056.24 -77.34 4056.24 -79.98V-339.26Q4056.24 -343.65 4051.36 -343.65L3979.58 -351.12Q3974.21 -351.12 3974.21 -355.52V-376.17Q3974.21 -380.57 3978.6 -380.57L4098.23 -398.58Q4100.19 -399.02 4104.58 -399.46H4132.41Q4137.3 -399.46 4137.3 -395.07V-43.07Q4137.3 -38.67 4142.18 -38.67L4214.44 -31.64Q4219.33 -31.64 4219.33 -26.81V-6.15Q4219.33 -2.2 4215.42 -1.76L4066.49 7.03Q4062.1 7.47 4061.61 2.64L4058.19 -42.19Z"/>'
    '<path class="g-t4" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M4263.56 -341.02Q4263.56 -345.41 4258.19 -345.41H4200.58Q4196.18 -345.41 4196.18 -349.37V-353.76Q4196.18 -356.4 4199.6 -359.03L4327.53 -475.05Q4331.92 -479 4335.34 -479H4340.23Q4344.62 -479 4344.62 -474.17V-391.55Q4344.62 -387.16 4349.5 -387.16H4482.31Q4487.2 -387.16 4487.2 -382.32V-350.24Q4487.2 -345.41 4482.31 -345.41H4349.5Q4344.62 -345.41 4344.62 -341.02V-101.51Q4344.62 -36.91 4408.58 -36.91Q4455.46 -36.91 4484.27 -58.45Q4486.22 -60.21 4489.15 -59.77Q4491.1 -59.33 4492.57 -58.45L4505.26 -36.04Q4506.24 -32.08 4502.33 -29.88Q4463.76 -6.59 4435.93 1.76Q4398.82 12.74 4360.24 12.74Q4319.23 12.74 4291.4 -10.11Q4263.56 -32.96 4263.56 -69.43V-341.02Z"/>'
    '<path class="g-dot" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M4591.01 -90.97Q4629.58 -90.97 4644.23 -59.33Q4648.62 -49.66 4648.62 -38.67Q4648.62 -17.58 4631.53 -3.08Q4612.98 12.74 4591.01 12.74Q4567.57 12.74 4550.72 -2.42Q4533.88 -17.58 4533.88 -38.67Q4533.88 -60.64 4550.48 -75.81Q4567.08 -90.97 4591.01 -90.97Z"/>'
    '<path class="g-c" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M4927.73 -403.42Q4997.06 -403.42 5058.58 -382.32Q5063.47 -380.57 5063.47 -377.93V-273.78Q5063.47 -269.82 5058.58 -269.82H5027.33Q5022.45 -269.82 5022.45 -273.78L5006.34 -341.89Q5006.34 -344.53 5002.43 -347.61Q4960.44 -365.19 4924.31 -365.19Q4859.85 -365.19 4821.77 -317.72Q4787.59 -275.1 4787.59 -214.89Q4787.59 -139.75 4824.21 -92.29Q4866.2 -37.79 4946.28 -37.79Q5005.85 -37.79 5059.56 -70.31Q5062.49 -72.07 5063.47 -71.19Q5064.44 -70.31 5065.42 -68.55L5079.58 -46.58Q5081.53 -43.51 5076.65 -40.43Q4991.2 12.74 4909.66 12.74Q4812.49 12.74 4755.36 -41.75Q4698.72 -94.92 4698.72 -182.81Q4698.72 -275.1 4761.22 -338.38Q4826.16 -403.42 4927.73 -403.42Z"/>'
    '<path class="g-o" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M5306.44 -364.31Q5241.49 -364.31 5210.24 -315.09Q5185.34 -275.98 5185.34 -213.13Q5185.34 -87.01 5260.54 -42.19Q5287.88 -25.93 5326.46 -25.93Q5447.06 -25.93 5447.06 -178.42Q5447.06 -253.56 5418.74 -301.9Q5382.61 -364.31 5306.44 -364.31ZM5319.13 -403.42Q5424.6 -403.42 5482.22 -348.05Q5538.37 -293.99 5538.37 -198.19Q5538.37 -106.35 5477.82 -47.46Q5415.32 12.74 5314.25 12.74Q5209.76 12.74 5151.65 -43.51Q5094.52 -98 5094.52 -192.48Q5094.52 -285.64 5154.58 -343.65Q5216.59 -403.42 5319.13 -403.42Z"/>'
    '<path class="g-m" stroke="currentColor" stroke-width="31.25" stroke-linejoin="round" paint-order="stroke" d="M5550.87 -380.57 5670.99 -398.58Q5676.85 -399.46 5681.24 -399.46H5705.17Q5710.05 -399.46 5710.05 -395.07V-356.4Q5782.31 -405.18 5855.07 -405.18Q5928.8 -405.18 5963.96 -347.61Q6036.22 -401.22 6120.21 -401.22Q6248.14 -401.22 6248.14 -270.7V-42.19Q6248.14 -37.79 6253.02 -37.79L6317.96 -31.64Q6323.33 -31.64 6323.33 -26.81V-4.39Q6323.33 0 6317.96 0H6104.09Q6099.21 0 6099.21 -4.39V-26.81Q6099.21 -31.64 6104.09 -31.64L6162.2 -37.79Q6167.08 -37.79 6167.08 -42.19V-243.9Q6167.08 -341.02 6075.28 -341.02Q6017.67 -341.02 5975.19 -316.85Q5979.09 -302.78 5979.09 -276.42V-42.19Q5979.09 -37.79 5983.98 -37.79L6042.08 -31.64Q6046.96 -31.64 6046.96 -26.81V-4.39Q6046.96 0 6042.08 0H5835.05Q5830.17 0 5830.17 -4.39V-26.81Q5830.17 -31.64 5835.05 -31.64L5893.15 -37.79Q5898.04 -37.79 5898.04 -42.19V-248.29Q5898.04 -345.41 5810.15 -345.41Q5760.83 -345.41 5714.93 -324.76Q5712.98 -323.88 5710.05 -321.24V-42.19Q5710.05 -37.79 5714.93 -37.79L5773.04 -31.64Q5777.92 -31.64 5777.92 -26.81V-4.39Q5777.92 0 5773.04 0H5554.29Q5548.92 0 5548.92 -4.39V-26.81Q5548.92 -31.64 5554.29 -31.64L5624.11 -37.79Q5628.99 -37.79 5628.99 -42.19V-339.26Q5628.99 -343.65 5624.11 -343.65L5552.33 -351.12Q5546.96 -351.12 5546.96 -355.52V-376.17Q5546.96 -380.57 5550.87 -380.57Z"/>'
    '</svg>'
)


def head(title: str, desc: str, canonical: str, *, depth: int, jsonld: str = "",
         og_type: str = "website") -> str:
    up = "../" * depth
    v = f"?v={ASSET_VER}" if ASSET_VER else ""
    fv = f"?v={FAVICON_VER}" if FAVICON_VER else ""
    return f"""<!doctype html>
<html lang="zh-Hans" data-theme="light" data-wire="all">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(canonical)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:type" content="{esc(og_type)}">
<meta property="og:url" content="{esc(canonical)}">
<meta property="og:image" content="{SITE}/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:site_name" content="sai-assets">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#F5F3ED" id="themeColorMeta">
<link rel="icon" type="image/svg+xml" href="{up}assets/favicon.svg{fv}">
<link rel="preload" href="{up}assets/fonts/geist-400.woff2" as="font" type="font/woff2" crossorigin>
<link rel="alternate" type="application/json" href="{up}catalog.json" title="catalog.json">
<link rel="stylesheet" href="{up}assets/all.css{v}">
<link rel="stylesheet" href="{up}assets/type.css{v}">
<link rel="stylesheet" href="{up}assets/site.css{v}">
<script>(function(){{var d=document.documentElement;d.classList.add('js');d.setAttribute('data-wire','all');var q=/[?&]theme=(light|dark)(?:&|$)/.exec(location.search);var t=q?q[1]:null;if(!t){{try{{t=localStorage.getItem('sai-assets-theme');}}catch(e){{}}}}if(t==='paper'||t==='sage')t='light';else if(t==='charcoal')t='dark';if(t!=='light'&&t!=='dark'){{t=(window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches)?'dark':'light';}}d.dataset.theme=t;var m=document.getElementById('themeColorMeta');if(m)m.setAttribute('content',t==='dark'?'#0E0E0C':'#F5F3ED');}})();</script>
{jsonld}<script src="{up}assets/site.js{v}" defer></script>
</head>
<body>
<a class="skip" href="#main">跳到主内容</a>
<header class="top">
  <div class="top-in">
    <a class="mark" href="{up}" aria-label="assets.ouuut.com — sai-assets 可复用网页资产库">{LOCKUP_SVG}<span class="mark-sub">可复用网页资产库</span></a>
    <nav class="top-nav" aria-label="站点">
      <a href="{up}#pk-list">索引</a>
      <a href="{up}catalog.json">catalog</a>
      <a href="{GH}" target="_blank" rel="noopener">源码</a>
    </nav>
    <div class="top-tools">
      <button class="icon-btn" id="theme-btn" type="button" aria-label="切换深浅色" title="切换深浅色">{THEME_ICON}</button>
      <a class="ghost" href="{GH}" target="_blank" rel="noopener"><span class="txt">GitHub</span><span aria-hidden="true"> ↗</span></a>
    </div>
  </div>
  <span class="scroll-progress-bar" id="scrollProgressBar" aria-hidden="true"></span>
</header>
"""


def row_html(row: dict, index: int) -> str:
    """左栏一行:缩略图 / 序号 / 名称 + 一句话 / 深浅 pill。

    筛选、搜索、键盘全跑在 data-* 上,不在渲染期查第二张表。
    """
    pill = {"dark": "暗", "light": "亮", "dual": "双模"}.get(row["modes"], "")
    thumb = (f'<img src="{esc(row["thumb"])}" alt="" width="160" height="100" loading="lazy" decoding="async">'
             if row["thumb"] else f'<span class="pk-nothumb nums" aria-hidden="true">{index:02d}</span>')
    search = " ".join([row["id"], row["title"], row["category"], CAT_CHIP.get(row["category"], ""),
                       row["modes"], " ".join(row["tags"]), row["when"], row["one_liner"]]).lower()
    desc = " ".join((row["one_liner"] or row["when"] or "").split(":")[0].split())[:64]
    pill_html = f'<span class="pk-pill">{pill}</span>' if pill else ""
    return (f'<li class="pk" data-id="{esc(row["id"])}" data-cat="{esc(row["category"])}"'
            f' data-hue="{esc(CAT_HUE.get(row["category"], "1"))}"'
            f' data-mode="{esc(row["modes"] or "none")}" data-search="{esc(search)}"'
            f' data-name="{esc(row["title"])}" data-when="{esc(row["when"])}"'
            f' data-cat-label="{esc(CAT_CHIP.get(row["category"], row["category"]))}"'
            f' data-mode-label="{esc(pill)}" data-preview="{esc(row["preview"] or "")}"'
            f' data-preview-url="{esc(row["preview_url"] or "")}"'
            f' data-sections="{esc(json.dumps(row["sections"], ensure_ascii=False))}">'
            f'<a class="pk-a" href="p/{esc(row["id"])}/">'
            f'<span class="pk-thumb">{thumb}</span>'
            f'<span class="pk-no nums">{index:02d}</span>'
            f'<span class="pk-txt"><b>{esc(row["title"])}</b><span>{esc(desc)}</span></span>'
            f'{pill_html}'
            f'</a></li>')


def stage_html(row: dict, preview: str | None, heavy: bool, up: str = "") -> str:
    if not preview and row.get("preview_url"):
        return (f'<div class="stage-inner" data-src="{esc(row["preview_url"])}" data-heavy="0">'
                f'<div class="poster"><span>载入外部站点…</span></div></div>')
    if not preview:
        return ('<div class="poster"><span>'
                + ("外部索引 · 内容在其本家仓库" if row["id"] in INDEX_ONLY else "本包没有预览页")
                + '</span></div>')
    src = f'{up}packs/{row["id"]}/{preview}'
    return (f'<div class="stage-inner" data-src="{esc(src)}" data-heavy="{"1" if heavy else "0"}">'
            f'<div class="poster"><span>载入预览…</span>'
            f'<button class="run" type="button">运行预览</button></div></div>')


_TAG_CACHE: dict[str, bool] = {}


def tag_exists(pid: str, ver: str) -> bool:
    """该包是否已有 `pack/<id>@<ver>` tag —— 固定版本 URL 只有打过 tag 才成立。"""
    key = f"{pid}@{ver}"
    if key not in _TAG_CACHE:
        r = subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/pack/{key}"],
                           cwd=ROOT, capture_output=True, text=True)
        _TAG_CACHE[key] = r.returncode == 0
    return _TAG_CACHE[key]


def snip_list(row: dict) -> list[tuple[str, str]]:
    """四段取用片段(详情页与探索器对话框共用一份口径,别再写第二套)。"""
    pid, ver = row["id"], row["version"]
    raw = f"{RAW}packs/{pid}/"
    cdn = f"{CDN}/{pid}@{ver}/packs/{pid}/"
    files = (row.get("pack") or {}).get("files") or {}

    def first(*keys: str) -> list[str]:
        out: list[str] = []
        for k in keys:
            v = files.get(k) or []
            out += [v] if isinstance(v, str) else list(v)
        return [x for x in out if isinstance(x, str) and x]

    # 零安装单文件:挑该包**真有**的主产物(主题/字体优先 css,组件/动效优先 src),
    # 不再写死 css/default.css —— ui / fx 包没有 css/ 目录,写死会给出 404 链接。
    primary = (first("css", "src", "tokens") or [row.get("pack", {}).get("entry") or "SKILL.md"])[0]
    # 版本面:只有打过 tag 的包才能用「固定版本」URL;其余跟随 main(否则整条链接 404)
    pinned = tag_exists(pid, ver)
    onefile = f"{cdn}{primary}" if pinned else f"{CDN_MAIN}/packs/{pid}/{primary}"
    if primary.endswith(".css"):
        onefile_code = f'<link rel="stylesheet" href="{onefile}">'
    elif primary.endswith(".js"):
        onefile_code = f'<script type="module" src="{onefile}"></script>'
    else:
        onefile_code = f"curl -O {onefile}"
    return [
        ("固定版本(CDN)" if pinned else "CDN(未打 tag · 跟随 main)", onefile_code),
        ("raw 直取(跟随 main)", f'curl -O {raw}SKILL.md'),
        ("仓库内落地", f'python scripts/apply.py {pid} --to <项目目录>'),
        ("整包下载", f'{SITE}/downloads/{pid}.zip' if not row["external"] else str(row.get("preview_url") or "")),
    ]


def install_html(row: dict, up: str) -> str:
    blocks = []
    for label, code in snip_list(row):
        blocks.append(
            f'<div class="snip"><div class="snip-head"><span>{esc(label)}</span>'
            f'<button class="copy" type="button" data-copy="{esc(code)}">复制</button></div>'
            f'<pre><code>{esc(code)}</code></pre></div>')
    return f'<div class="snips">{"".join(blocks)}</div>'


def code_html(row: dict, up: str) -> str:
    if not row["code"]:
        return '<p class="muted">本包没有可内嵌的文本产物,内容见本家仓库。</p>'
    heads, panes = [], []
    for i, f in enumerate(row["code"]):
        sel = " selected" if i == 0 else ""
        heads.append(f'<button class="tab{sel}" type="button" role="tab" aria-selected="{"true" if i == 0 else "false"}" '
                     f'data-tab="f{i}">{esc(f["label"])}</button>')
        body = (f'<p class="muted">文件 {f["size"] // 1024} KB,超出内嵌上限,'
                f'<a href="{GH}/blob/main/packs/{esc(row["id"])}/{esc(f["rel"])}">在 GitHub 打开</a></p>'
                if f.get("too_big") else
                f'<pre><code>{esc(f["text"])}</code></pre>')
        head_btn = "" if f.get("too_big") else (
            '<button class="copy" type="button" data-copy-file="' + esc(f["rel"]) + '">复制</button>')
        panes.append(f'<div class="pane{sel}" role="tabpanel" id="f{i}">'
                     f'<div class="pane-head"><code>{esc(f["rel"])}</code>{head_btn}</div>{body}</div>')
    return (f'<div class="tabs" role="tablist">{"".join(heads)}</div>'
            f'<div class="panes">{"".join(panes)}</div>')


def write_page(path: Path, html: str) -> None:
    """写 HTML 页:整页包在 Cloudflare 的 `email_off` 注释里。

    为什么:CF 的 Email Obfuscation 会把页面里像邮箱的串(典型是 CDN 链接里的
    `.../sai-assets@pack/<id>@<ver>/...`)替换成 `__cf_email__` 锚点 —— 浏览器里
    由 CF 的 decode 脚本还原,但**抓 HTML 的下游(agent / 爬虫 / 我们的闸)拿到的是残片**。
    本站在展示的正是包内文本与取用 URL,没有需要保护的邮箱,整页关掉更合适。
    """
    i = html.find("<body")
    assert i >= 0, "页面缺少 <body>"
    j = html.find(">", i) + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html[:j] + "<!--email_off-->" + html[j:] + "<!--/email_off-->\n</body>\n</html>\n",
                    encoding="utf-8")


def page_footer(up: str, updated: str) -> str:
    return f"""<footer class="foot">
  <div class="foot-in">
    <div class="foot-top">
      <a class="foot-brand" href="{up}" aria-label="assets.ouuut.com">{LOCKUP_SVG}</a>
      <nav class="foot-siblings" aria-label="ouuut 家族站点">
        <a href="https://ouuut.com/" target="_blank" rel="noopener">ouuut.com ↗</a>
        <a href="https://japan.ouuut.com/" target="_blank" rel="noopener">japan.ouuut.com ↗</a>
        <a href="https://find.ouuut.com/" target="_blank" rel="noopener">find.ouuut.com ↗</a>
        <a href="https://tmmd.ouuut.com/" target="_blank" rel="noopener">tmmd.ouuut.com ↗</a>
        <a href="https://make.ouuut.com/" target="_blank" rel="noopener">make.ouuut.com ↗</a>
        <a href="https://assets.ouuut.com/">assets.ouuut.com</a>
        <a href="https://input.ouuut.com/" target="_blank" rel="noopener">input.ouuut.com ↗</a>
        <a href="https://saaaai.com/" target="_blank" rel="noopener">saaaai.com ↗</a>
      </nav>
    </div>
    <div class="foot-mid">
      <span>本站用库内 <code>ouuut-editorial</code> 包与 Wireframe Studio 线框规范构建 · 许可见各包 <code>pack.json</code></span>
      <span class="foot-links">
        <a href="{up}catalog.json">catalog.json</a>
        <a href="{up}assets/app.json">app.json</a>
        <a href="{GH}" target="_blank" rel="noopener">源码</a>
        <a href="mailto:out@ouuut.com">out@ouuut.com</a>
      </span>
    </div>
    <div class="foot-bottom">
      <span><a href="https://saaaai.com/" rel="author me" target="_blank" rel="noopener">中本蔡 / NAKAMOTO SAI</a> · 静态生成 · 更新 {esc(updated)}</span>
    </div>
  </div>
</footer>
"""

# ---------------------------------------------------------------- 页面
WIDTHS = {"desktop": (1280, 800), "tablet": (834, 1112), "phone": (390, 844)}
MODE_LABEL = {"dark": "暗", "light": "亮", "dual": "双模"}


def render_home(rows: list[dict], updated: str) -> str:
    """首页 = 「列表栏 + 常驻预览框」的探索器。

    三件事同屏:挑(列表/筛选/键盘)、看(自己的预览页,宽度可切)、拿(取用片段)。
    状态进 URL(?pack=&w=&s=),刷新/分享不丢;没有 JS 时退化成一份完整的可点索引。
    """
    shown = [r for r in rows if r["category"] in CAT_ORDER]
    ordered = sorted(shown, key=lambda r: (CAT_ORDER.index(r["category"]), 0 if r["id"] == "ouuut-editorial" else 1, r["id"]))
    rows_html = "\n".join(row_html(r, i + 1) for i, r in enumerate(ordered))
    counts = {c: sum(1 for r in rows if r["category"] == c) for c in CAT_ORDER}
    chips = [f'<button class="chip on" type="button" data-cat="all" data-hue="1" aria-pressed="true">'
             f'全部<em>{len(rows)}</em></button>']
    for c in CAT_ORDER:
        if counts[c]:
            chips.append(f'<button class="chip" type="button" data-cat="{c}" data-hue="{CAT_HUE.get(c, "1")}" aria-pressed="false">'
                         f'{esc(CAT_CHIP[c])}<em>{counts[c]}</em></button>')
    mode_counts: dict[str, int] = {}
    for r in rows:
        mode_counts[r["modes"] or "none"] = mode_counts.get(r["modes"] or "none", 0) + 1
    n_moded = sum(v for k, v in mode_counts.items() if k != "none")
    mode_chips = [f'<button class="chip on" type="button" data-mode="all" data-hue="1" aria-pressed="true">'
                  f'全部<em>{n_moded}</em></button>']
    mode_hues = {"dark": "4", "light": "2", "dual": "5"}
    for key in ("dark", "light", "dual"):
        if mode_counts.get(key):
            mode_chips.append(f'<button class="chip" type="button" data-mode="{key}" data-hue="{mode_hues[key]}" aria-pressed="false">'
                              f'{MODE_LABEL[key]}<em>{mode_counts[key]}</em></button>')
    n_surf = sum(surfaces(r) for r in rows)
    seeded = next((r for r in ordered if r["id"] == "ouuut-editorial"), next((r for r in ordered if r["preview"]), ordered[0]))
    payload = {}
    for r in rows:
        payload[r["id"]] = {
            "name": r["title"],
            "snips": [[label, code] for label, code in snip_list(r)],
        }
    body_json = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    jsonld = ld({
        "@context": "https://schema.org", "@type": "WebSite", "name": "sai-assets",
        "url": SITE + "/",
        "description": "可复用网页资产库:主题配色、排版配方、网页动效、UI 组件",
        "license": "https://opensource.org/license/mit", "sameAs": [GH],
    })
    return (head("sai-assets · 可复用网页资产库",
                 f"{len(rows)} 个可复用网页资产包:{('、'.join(CAT_CHIP[c] for c in CAT_ORDER if counts[c]))}"
                 f"。每一包 = 入口 + 产物 + 配对规则 + 断言,带活预览与整包下载。",
                 SITE + "/", depth=0, jsonld=jsonld)
            + f"""<main id="main" class="ex">
  <div class="ex-grid">
    <aside class="rail" aria-label="资产列表">
      <div class="rail-top">
        <h1 class="rail-h1">可复用的网页资产库</h1>
        <p class="rail-lede">挑一个包,右边就是它自己的预览页;宽度可切手机。</p>
        <div class="rail-counts">
          <span><b class="nums">{len(rows)}</b>包</span>
          <span><b class="nums">{n_surf}</b>可看面</span>
          <span><b class="nums">{len([c for c in CAT_ORDER if counts[c]])}</b>类目</span>
          <span><b class="nums">{esc(updated[5:])}</b>更新</span>
        </div>
        <fieldset class="facet">
          <legend class="eyebrow">类目</legend>
          <div class="chips" role="group" aria-label="按类目筛选">{"".join(chips)}</div>
        </fieldset>
        <fieldset class="facet">
          <legend class="eyebrow">深浅</legend>
          <div class="chips" role="group" aria-label="按深浅筛选">{"".join(mode_chips)}</div>
        </fieldset>
        <div class="rail-search">
          <label class="sr" for="q">搜索资产</label>
          <input id="q" type="search" placeholder="搜索 id / 标签 / 场景" autocomplete="off">
          <kbd aria-hidden="true">/</kbd>
        </div>
      </div>
      <ol class="pk-list" id="pk-list" data-seed="{esc(seeded["id"])}">
{rows_html}
      </ol>
      <p class="pk-empty" id="pk-empty" hidden>没有匹配的资产。<button class="txt-btn" id="pk-reset" type="button">清空筛选</button></p>
      <ul class="rail-hints" aria-label="键盘操作">
        <li><kbd>↑</kbd><kbd>↓</kbd><span>切换</span></li>
        <li><kbd>↵</kbd><span>取用</span></li>
        <li><kbd>o</kbd><span>详情</span></li>
        <li><kbd>/</kbd><span>搜索</span></li>
        <li><kbd>esc</kbd><span>关闭</span></li>
      </ul>
    </aside>

    <section class="stage-col" aria-label="预览与取用" data-hue="{esc(CAT_HUE.get(seeded["category"], "1"))}">
      <header class="stage-head-live">
        <div class="stage-head-info">
          <p class="stage-title">
            <span class="nums" id="h-no">01</span>
            <span class="sep" aria-hidden="true">·</span>
            <span id="h-name">{esc(seeded["title"])}</span>
            <span class="pill" id="h-mode" hidden></span>
            <span class="pill" id="h-cat">{esc(CAT_CHIP.get(seeded["category"], seeded["category"]))}</span>
          </p>
          <p class="stage-when" id="h-when">{esc(seeded["when"])}</p>
        </div>
        <div class="stage-actions">
          <button class="btn-primary" type="button" id="btn-use">取用<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M8 12h8M12.5 8.5 16 12l-3.5 3.5"/></svg></button>
          <a class="btn-ghost" id="h-detail" href="p/{esc(seeded["id"])}/">详情与断言</a>
        </div>
      </header>

      <div class="frame" id="frame">
        <div class="frame-bar">
          <button class="icon-btn sq" type="button" id="prev" aria-label="上一个包" title="上一个 (k)">‹</button>
          <button class="icon-btn sq" type="button" id="next" aria-label="下一个包" title="下一个 (j)">›</button>
          <label class="seg-label" for="sect">段</label>
          <select id="sect" aria-label="预览段">
            <option value="">整页</option>
          </select>
          <fieldset class="widthseg" aria-label="预览宽度">
            <button type="button" data-w="desktop" class="on" aria-pressed="true">桌面</button>
            <button type="button" data-w="tablet" aria-pressed="false">平板</button>
            <button type="button" data-w="phone" aria-pressed="false">手机</button>
          </fieldset>
          <button class="txt-btn ml" type="button" id="reload">重新加载</button>
          <button class="txt-btn" type="button" id="hide" aria-pressed="false">隐藏预览</button>
        </div>
        <div class="urlbar">
          <span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>
          <code id="url">packs/{esc(seeded["id"])}/{esc(seeded["preview"] or "")}</code>
          <a class="txt-btn" id="open-new" href="packs/{esc(seeded["id"])}/{esc(seeded["preview"] or "")}" target="_blank" rel="noopener">新窗口 ↗</a>
        </div>
        <div class="viewport" id="viewport">
          <div class="fit" id="fit">
          <div class="scaler" id="scaler">
            <iframe id="pv" title="包预览" loading="eager" referrerpolicy="no-referrer"
                    sandbox="allow-scripts allow-same-origin allow-forms allow-popups"{f' src="packs/{esc(seeded["id"])}/{esc(seeded["preview"])}"' if seeded["preview"] else ""}></iframe>
          </div>
          </div>
          <div class="frame-empty" id="pv-empty" hidden><p id="pv-empty-msg">这个包没有本地预览页 —— 完整内容见详情页。</p><a class="btn-primary" id="pv-empty-link" href="#" target="_blank" rel="noopener" hidden>打开线上作品 ↗</a></div>
        </div>
      </div>
    </section>
  </div>

  <dialog class="use" id="use" aria-label="取用片段">
    <div class="use-in">
      <header class="use-head">
        <div>
          <p class="eyebrow">取用</p>
          <h2 id="use-name">—</h2>
        </div>
        <button class="icon-btn sq" type="button" id="use-close" aria-label="关闭">×</button>
      </header>
      <div class="snips" id="use-snips"></div>
      <p class="use-foot"><a id="use-detail" href="#">详情页(元数据 · 断言 · 代码)</a>
        <span class="muted">取用后请在项目 <code>design-lock.json</code> 的 <code>assets[]</code> 记一行。</span></p>
    </div>
  </dialog>

  <script type="application/json" id="pack-json">{body_json}</script>
</main>
"""
            + page_footer("", updated))


WIDTHS = {"desktop": (1280, 800), "tablet": (834, 1112), "phone": (390, 844)}
MODE_LABEL = {"dark": "暗", "light": "亮", "dual": "双模"}


def render_detail(row: dict, rows: list[dict], updated: str) -> str:
    up = "../../"
    demos = ""
    if row["demos"]:
        chips = "".join(f'<a href="demo/{esc(d["slug"])}/">{esc(d["label"])}</a>' for d in row["demos"])
        demos = f'<div class="demos" role="group" aria-label="子 demo">{chips}</div>'
    stage = stage_html(row, row["preview"], row["heavy"], up)
    attrs = ""
    if row["attribution"]:
        items = "".join(
            f'<li>{esc(a.get("name", "—"))}'
            + (f' · <a href="{esc(a["url"])}" target="_blank" rel="noopener">来源</a>' if a.get("url") else "")
            + f' · {esc(a.get("license", "—"))}<div class="what">{esc(a.get("what", ""))}</div></li>'
            for a in row["attribution"])
        attrs = f'<div class="block"><h2>归属与许可</h2><ul class="attr">{items}</ul></div>'
    verified = ""
    if row["verified"]:
        verified = (f'<div class="block"><h2>验证证据</h2>'
                    f'<p class="muted">{esc(row["verified"].get("date", ""))} · '
                    f'<code>{esc(row["verified"].get("how", ""))}</code></p>'
                    f'<pre class="evidence"><code>{esc(row["verified"].get("evidence", ""))}</code></pre></div>')
    meta_rows = [("类目", CAT_TITLE.get(row["category"], row["category"])),
                 ("版本", "v" + row["version"]),
                 ("许可", row["license"]),
                 ("规模", f'{row["files_n"]} 文件 · {row["kb"]} KB')]
    if row["origin"].get("project"):
        meta_rows.append(("来源", f'{row["origin"].get("project")} · {row["origin"].get("path", "")}'))
    dl = "".join(f'<dt>{esc(k)}</dt><dd>{esc(v)}</dd>' for k, v in meta_rows)
    tags = "".join(f'<li>{esc(t)}</li>' for t in row["tags"])
    jsonld = ld({
        "@context": "https://schema.org", "@type": "CreativeWork", "name": row["title"],
        "identifier": row["id"], "version": row["version"], "license": row["license"],
        "description": row["when"] or row["one_liner"], "codeRepository": GH,
        "url": f"{SITE}/p/{row['id']}/", "keywords": ", ".join(row["tags"]),
    })
    return (head(f'{row["title"]} · sai-assets', (row["when"] or row["one_liner"])[:150],
                 f'{SITE}/p/{row["id"]}/', depth=2, jsonld=jsonld, og_type="article")
            + f"""<main id="main" data-hue="{esc(CAT_HUE.get(row["category"], "1"))}">
    <a href="{up}">索引</a><span aria-hidden="true">/</span>
    <a href="{up}#{esc(row['category'])}">{esc(CAT_CHIP.get(row['category'], row['category']))}</a>
    <span aria-hidden="true">/</span><span aria-current="page">{esc(row['id'])}</span>
  </nav>
  <header class="item-head">
    <h1>{esc(row['title'])}</h1>
    <div class="item-meta">
      <code>{esc(row['id'])}</code><span class="sep" aria-hidden="true">/</span>
      <span>v{esc(row['version'])}</span><span class="sep" aria-hidden="true">/</span>
      <span>{esc(row['license'])}</span><span class="sep" aria-hidden="true">/</span>
      <span>{esc(CAT_TITLE.get(row['category'], row['category']))}</span><span class="sep" aria-hidden="true">/</span>
      <span>{row['files_n']} 文件 · {row['kb']} KB</span>
    </div>
  </header>
  <section class="stage-wrap">
    <div class="stage-head">
      <button class="on" type="button" data-w="1280">桌面</button>
      <button type="button" data-w="834">平板</button>
      <button type="button" data-w="390">手机</button>
      <span class="divider" aria-hidden="true"></span>
      <button type="button" id="reload">重新加载</button>
      <span class="spacer"></span>
      {f'<a href="{up}packs/{esc(row["id"])}/{esc(row["preview"])}" target="_blank" rel="noopener">新窗口 ↗</a>' if row['preview'] else ''}
    </div>
    <div class="stage" id="stage">{stage}</div>
    {demos}
  </section>
  <div class="intro">
    <p class="lede-row">{md_inline(row['when'] or row['one_liner'])}</p>
    {f'<details class="notfor"><summary>不适用场景</summary><p>{md_inline(row["not_for"])}</p></details>' if row['not_for'] else ''}
  </div>
  <div class="cols">
    <section>
      <div class="block"><h2>元数据</h2><dl class="meta-list">{dl}</dl></div>
      <div class="block"><h2>标签</h2><ul class="tags">{tags}</ul></div>
      {verified}
      {attrs}
    </section>
    <section>
      <div class="block"><h2>取用</h2>{install_html(row, up)}</div>
      <div class="block"><h2>源码与规则</h2><div class="code-box">{code_html(row, up)}</div></div>
    </section>
  </div>
  <p class="back"><a href="{up}">← 回索引</a></p>
</main>
"""
            + page_footer(up, updated))


def render_demo(row: dict, demo: dict, updated: str) -> str:
    up = "../../../../"
    rel = f'{up}packs/{row["id"]}/{demo["path"]}'
    title = demo["label"] if row["id"] in demo["label"] else f'{demo["label"]} · {row["title"]}'
    return (head(f'{title} · sai-assets', f'{row["title"]} 的子 demo:{demo["label"]}',
                 f'{SITE}/p/{row["id"]}/demo/{demo["slug"]}/', depth=4)
            + f"""<main id="main" data-hue="{esc(CAT_HUE.get(row["category"], "1"))}">
    <a href="{up}">索引</a><span aria-hidden="true">/</span>
    <a href="{up}p/{esc(row['id'])}/">{esc(row['id'])}</a>
    <span aria-hidden="true">/</span><span aria-current="page">{esc(demo['label'])}</span>
  </nav>
  <header class="item-head">
    <h1>{esc(demo['label'])}</h1>
    <div class="item-meta"><code>{esc(row['id'])}</code><span class="sep" aria-hidden="true">/</span><span>子 demo</span></div>
    <p class="lede-row">{md_inline(row['when'])}</p>
  </header>
  <section class="stage-wrap">
    <div class="stage-head">
      <button class="on" type="button" data-w="1280">桌面</button>
      <button type="button" data-w="834">平板</button>
      <button type="button" data-w="390">手机</button>
      <span class="divider" aria-hidden="true"></span>
      <button type="button" id="reload">重新加载</button>
      <span class="spacer"></span>
      <a href="{esc(rel)}" target="_blank" rel="noopener">新窗口 ↗</a>
    </div>
    <div class="stage" id="stage">{stage_html({**row, 'id': row['id']}, demo['path'], demo['heavy'], up)}</div>
  </section>
  <p class="back"><a href="{up}p/{esc(row['id'])}/">← 回 {esc(row['id'])}</a></p>
</main>
"""
            + page_footer(up, updated))


def render_404(rows: list[dict], updated: str) -> str:
    links = "".join(f'<li><a href="/p/{esc(r["id"])}/">{esc(r["title"])}</a></li>' for r in rows[:8])
    return (head("页面不存在 · sai-assets", "没找到这个页面。", SITE + "/404", depth=0)
            + f"""<main id="main" class="notfound">
  <h1>404 · 没找到这个页面</h1>
  <p class="lede">链接可能已经换了位置。回 <a href="/">目录</a> 看看,或从下面几包进:</p>
  <ul class="plain">{links}</ul>
</main>
""" + page_footer("", updated))


# ---------------------------------------------------------------- 产物写出
def write_zip(zip_path: Path, pack_dir: Path) -> None:
    """确定性 zip:条目排序 + 固定 mtime,重复构建字节一致。"""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(f for f in pack_dir.rglob("*") if f.is_file())
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in files:
            info = zipfile.ZipInfo(f"{pack_dir.name}/{f.relative_to(pack_dir).as_posix()}",
                                   date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, f.read_bytes())


def write_meta(dist: Path, rows: list[dict], updated: str) -> None:
    urls = [f"{SITE}/"] + [f"{SITE}/p/{r['id']}/" for r in rows]
    for r in rows:
        urls += [f"{SITE}/p/{r['id']}/demo/{d['slug']}/" for d in r["demos"]]
    body = "\n".join(f"  <url><loc>{u}</loc><lastmod>{updated}</lastmod></url>" for u in urls)
    (dist / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + body + "\n</urlset>\n",
        encoding="utf-8")
    (dist / "robots.txt").write_text(
        "User-agent: *\nAllow: /\n\n"
        "User-agent: OAI-SearchBot\nAllow: /\nUser-agent: GPTBot\nAllow: /\n"
        "User-agent: ClaudeBot\nAllow: /\nUser-agent: PerplexityBot\nAllow: /\n\n"
        f"Sitemap: {SITE}/sitemap.xml\n"
        f"Llms-txt: {SITE}/llms.txt\n", encoding="utf-8", newline="\n")
    ordered_rows = sorted(
        rows,
        key=lambda x: (CAT_ORDER.index(x["category"]) if x["category"] in CAT_ORDER else 99, x["id"]),
    )
    lines = [f"# sai-assets", "",
             "> 可复用网页资产库:主题配色与字体、排版配方、网页动效、UI 组件、动效引擎与外部参考观测。",
             "> 一包 = 入口(SKILL.md)+ 产物(css/tokens/preview)+ 配对规则(docs/usage.md)+ 断言(scripts/assert_tokens.py)。",
             f"> 机器目录:{SITE}/catalog.json · 站点清单:{SITE}/assets/app.json · 完整索引:{SITE}/llms-full.txt", "",
             f"许可:各包 pack.json 的 license;外部包只做索引。源码:{GH}", "", "## 包"]
    for r in ordered_rows:
        lines.append(f"- [{r['id']}]({SITE}/p/{r['id']}/) v{r['version']} · {CAT_CHIP.get(r['category'], r['category'])}: "
                     + (r["one_liner"] or r["when"]).strip())
    (dist / "llms.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    full_lines = [
        "# sai-assets · 完整资产手册 (llms-full.txt)",
        "",
        "> 可复用网页资产库:主题配色与字体、排版配方、网页动效、UI 组件、动效引擎与外部参考观测。",
        "> 一包 = 入口(SKILL.md)+ 产物(css/tokens/src/preview)+ 配对规则(docs/usage.md)+ 断言(scripts/assert_tokens.py)+ 归属(pack.json)。",
        f"> 站点:{SITE}/ · 精简索引:{SITE}/llms.txt · 机器目录:{SITE}/catalog.json · 站点清单:{SITE}/assets/app.json · 源码:{GH}",
        "",
        "## 通用安装与取用指引",
        "",
        "1. 在线预览与筛选: 打开 https://assets.ouuut.com 浏览实时预览、切换桌面/平板/手机视口并复制取用片段。",
        f"2. 克隆与检索: `git clone --depth 1 {GH}.git`，先读 `catalog.json` (≤8KB)，再按需阅读 `packs/<id>/SKILL.md` 与 `docs/usage.md`。",
        "3. 拷贝式落地(零运行时依赖): `python scripts/apply.py <id> --to <目标项目目录>`，并在消费项目的 `design-lock.json` 中记录 `assets[]` 版本。",
        "4. 单文件直引 / 整包下载: 使用各包下方提供的 jsDelivr CDN 链接、GitHub raw 直链或确定性 zip 包 (`https://assets.ouuut.com/downloads/<id>.zip`)。",
        "",
        f"## 全部资产包详情 ({len(ordered_rows)} 包)",
        "",
    ]
    for r in ordered_rows:
        cat_label = CAT_TITLE.get(r["category"], r["category"])
        mode_label = MODE_LABEL.get(r["modes"], "通用")
        tags_str = ", ".join(r["tags"]) if r["tags"] else "—"
        summary = (r["one_liner"] or r["when"] or "—").strip()
        when_str = (r["when"] or summary).strip()
        not_for_str = (r["not_for"] or "—").strip()
        full_lines.extend([
            f"### {r['title']} (`{r['id']}` · v{r['version']})",
            "",
            f"- 详情页: {SITE}/p/{r['id']}/",
            f"- 类目: {cat_label} (`{r['category']}`) · 模式: {mode_label} · 许可: {r['license']} · 规模: {r['files_n']} 文件 / {r['kb']} KB",
            f"- 标签: {tags_str}",
            f"- 简介: {summary}",
            f"- 适用范围 (When to use): {when_str}",
            f"- 不适用场景 (Not for): {not_for_str}",
        ])
        if r["preview"]:
            full_lines.append(f"- 在线预览: {SITE}/packs/{r['id']}/{r['preview']}")
        elif r.get("preview_url"):
            full_lines.append(f"- 外部预览: {r['preview_url']}")
        if r["demos"]:
            demo_links = ", ".join(f"[{d['label']}]({SITE}/p/{r['id']}/demo/{d['slug']}/)" for d in r["demos"])
            full_lines.append(f"- 子 Demo ({len(r['demos'])}): {demo_links}")
        full_lines.append("- 安装指引:")
        for label, code in snip_list(r):
            full_lines.append(f"  - {label}: `{code}`")
        full_lines.append("")
    (dist / "llms-full.txt").write_text("\n".join(full_lines).rstrip() + "\n", encoding="utf-8")
    (dist / "BingSiteAuth.xml").write_text(
        '<?xml version="1.0"?>\n'
        "<users>\n"
        f"\t<user>{BING_SITE_AUTH}</user>\n"
        "</users>\n", encoding="utf-8", newline="\n")
    (dist / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, encoding="utf-8", newline="\n")
    (dist / "_headers").write_text(
        "/*\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  Permissions-Policy: geolocation=(), microphone=(), camera=(), payment=(), usb=()\n"
        "  X-Frame-Options: SAMEORIGIN\n"
        "  Cache-Control: public, max-age=300\n"
        "/packs/*\n"
        "  Cache-Control: public, max-age=3600\n"
        "/assets/*\n"
        "  Cache-Control: public, max-age=3600\n"
        "/downloads/*\n"
        "  Cache-Control: public, max-age=3600\n", encoding="utf-8")


def write_app_json(dist: Path, rows: list[dict], updated: str) -> None:
    items = []
    for r in rows:
        items.append({
            "id": r["id"], "title": r["title"], "category": r["category"], "version": r["version"],
            "license": r["license"], "tags": r["tags"], "when": r["when"], "not_for": r["not_for"],
            "one_liner": r["one_liner"], "external": r["external"], "canonical_home": r["canonical_home"],
            "preview": f'packs/{r["id"]}/{r["preview"]}' if r["preview"] else None,
            "heavy": r["heavy"],
            "demos": [{"slug": d["slug"], "label": d["label"], "page": f'p/{r["id"]}/demo/{d["slug"]}/'} for d in r["demos"]],
            "page": f'p/{r["id"]}/', "zip": None if r["external"] else f'downloads/{r["id"]}.zip',
            "preview_url": r.get("preview_url"),
            "files": r["files_n"], "kb": r["kb"], "swatches": r["swatches"],
        })
    cats = [{"id": c, "title": CAT_TITLE[c], "chip": CAT_CHIP[c],
             "count": sum(1 for r in rows if r["category"] == c)} for c in CAT_ORDER if any(r["category"] == c for r in rows)]
    (dist / "assets" / "app.json").write_text(json.dumps(
        {"schema": 1, "site": SITE, "repo": REPO, "updated": updated,
         "counts": {"packs": len(rows), "surfaces": sum(surfaces(r) for r in rows)},
         "categories": cats, "items": items}, ensure_ascii=False, indent=1), encoding="utf-8")


def verify(out: Path, rows: list[dict]) -> None:
    """构建自检:任一不成立即非零退出(CI 里等于阻断部署)。"""
    bad: list[str] = []
    home = (out / "index.html").read_text(encoding="utf-8")
    n_rows = home.count('<li class="pk" ')
    if n_rows != len(rows):
        bad.append(f"探索器行数 {n_rows} != 包数 {len(rows)}")
    for need in ('id="pk-list"', 'id="pv"', 'id="use"', 'id="pack-json"', 'class="widthseg"'):
        if need not in home:
            bad.append(f"首页缺探索器零件 {need}")
    # 缩略图:有图就必须拷进 dist,且列表里真的用上了
    with_thumb = [r for r in rows if r["thumb"]]
    for r in with_thumb:
        if not (out / r["thumb"]).is_file():
            bad.append(f"缺缩略图 {r['thumb']}")
        if r["thumb"] not in home:
            bad.append(f"缩略图没进列表 {r['id']}")
    if with_thumb and len(with_thumb) < len([r for r in rows if r["preview"]]) - 3:
        bad.append(f"缩略图覆盖太少:{len(with_thumb)} 张,{len([r for r in rows if r['preview']])} 个包有预览")
    for r in rows:
        page = out / "p" / r["id"] / "index.html"
        if not page.is_file():
            bad.append(f"缺详情页 {r['id']}")
        if r["preview"] and not (out / "packs" / r["id"] / r["preview"]).is_file():
            bad.append(f"缺预览文件 {r['id']}/{r['preview']}")
        if not r["external"]:
            z = out / "downloads" / f'{r["id"]}.zip'
            if not z.is_file():
                bad.append(f"缺 zip {r['id']}")
            else:
                with zipfile.ZipFile(z) as zf:
                    names = zf.namelist()
                if f'{r["id"]}/pack.json' not in names:
                    bad.append(f"zip 内缺 pack.json: {r['id']}")
        for d in r["demos"]:
            if not (out / "p" / r["id"] / "demo" / d["slug"] / "index.html").is_file():
                bad.append(f"缺子 demo 页 {r['id']}/{d['slug']}")
    # 站点外壳不许有外部子资源(零外链运行);出站 <a> 链接不算
    for f in [out / "index.html", out / "404.html"] + [out / "p" / r["id"] / "index.html" for r in rows]:
        html = f.read_text(encoding="utf-8")
        for tag in re.finditer(r"<link\b[^>]*>", html):
            s = tag.group(0)
            rel = (re.search(r'rel="([^"]+)"', s) or [None, ""])[1]
            href = (re.search(r'href="([^"]+)"', s) or [None, ""])[1]
            if rel in {"stylesheet", "preload", "prefetch", "icon", "manifest"} and href.startswith("http"):
                bad.append(f"{f.name} 外链资源 {href}")
        for m in re.finditer(r'<script[^>]+src="(https?://[^"]+)"', html):
            bad.append(f"{f.name} 外链脚本 {m.group(1)}")
        for m in re.finditer(r'<iframe[^>]+src="(https?://[^"]+)"', html):
            bad.append(f"{f.name} 外链 iframe {m.group(1)}")
    if not (out / "og.png").is_file():
        bad.append("缺 og.png(分享卡)")
    n_url = (out / "sitemap.xml").read_text(encoding="utf-8").count("<url>")
    want = 2 + len(rows) + sum(len(r["demos"]) for r in rows) - 1
    if n_url != want:
        bad.append(f"sitemap url {n_url} != 预期 {want}")
    robots = (out / "robots.txt").read_text(encoding="utf-8")
    if f"Llms-txt: {SITE}/llms.txt" not in robots:
        bad.append("robots.txt 缺 Llms-txt 声明")
    if not (out / "llms.txt").is_file() or not (out / "llms.txt").read_text(encoding="utf-8").strip():
        bad.append("缺 llms.txt")
    if not (out / "llms-full.txt").is_file() or not (out / "llms-full.txt").read_text(encoding="utf-8").strip():
        bad.append("缺 llms-full.txt")
    bing_file = out / "BingSiteAuth.xml"
    if not bing_file.is_file() or f"<user>{BING_SITE_AUTH}</user>" not in bing_file.read_text(encoding="utf-8"):
        bad.append("缺 BingSiteAuth.xml 或验证串不匹配")
    idx_file = out / f"{INDEXNOW_KEY}.txt"
    if not idx_file.is_file() or idx_file.read_text(encoding="utf-8").strip() != INDEXNOW_KEY:
        bad.append("缺 IndexNow 密钥文件或内容不匹配")
    if bad:
        raise SystemExit("FAIL verify: " + "; ".join(bad))
    print(f"PASS verify: {len(rows)} 包 · 详情页/预览/zip/子 demo/sitemap 全对 · 零外部子资源")


def build(out: Path) -> None:
    global ASSET_VER, FAVICON_VER
    updated = stamp()
    rows = load_packs()
    if not rows:
        raise SystemExit("没有找到 packs/*/pack.json —— 别在空目录上跑")
    if out.exists():
        shutil.rmtree(out)
    (out / "assets").mkdir(parents=True)
    (out / "downloads").mkdir()
    shutil.copytree(PACKS, out / "packs")
    for f in sorted(SHELL.glob("*")):
        if not f.is_file():
            continue
        if f.name == "og.png":          # 分享卡放站根:og:image 指向 {SITE}/og.png
            shutil.copy2(f, out / f.name)
        elif f.name == "favicon.svg":
            shutil.copy2(f, out / f.name)
            shutil.copy2(f, out / "assets" / f.name)
        else:
            shutil.copy2(f, out / "assets" / f.name)
    if (SHELL / "fonts").is_dir():
        shutil.copytree(SHELL / "fonts", out / "assets" / "fonts")
    # 站点外壳直接吃库内 ouuut-editorial 的 token / 排版层(取用示例,不做第二份)
    ed = PACKS / "ouuut-editorial" / "css"
    shutil.copy2(ed / "all.css", out / "assets" / "all.css")
    shutil.copy2(ed / "type.css", out / "assets" / "type.css")
    if THUMBS.is_dir():
        shutil.copytree(THUMBS, out / "assets" / "thumbs")
    h = hashlib.sha256()
    for name in ("site.css", "site.js", "all.css", "type.css", "favicon.svg"):
        h.update((out / "assets" / name).read_bytes())
    ASSET_VER = h.hexdigest()[:8]
    FAVICON_VER = hashlib.sha256((out / "assets" / "favicon.svg").read_bytes()).hexdigest()[:8]
    shutil.copy2(ROOT / "catalog.json", out / "catalog.json")

    write_page(out / "index.html", render_home(rows, updated))
    write_page(out / "404.html", render_404(rows, updated))
    for r in rows:
        d = out / "p" / r["id"]
        d.mkdir(parents=True, exist_ok=True)
        write_page(d / "index.html", render_detail(r, rows, updated))
        for demo in r["demos"]:
            dd = d / "demo" / demo["slug"]
            dd.mkdir(parents=True, exist_ok=True)
            write_page(dd / "index.html", render_demo(r, demo, updated))
        if not r["external"]:
            write_zip(out / "downloads" / f'{r["id"]}.zip', r["dir"])
    write_app_json(out, rows, updated)
    write_meta(out, rows, updated)

    n_pages = 2 + len(rows) + sum(len(r["demos"]) for r in rows)
    n_files = sum(1 for _ in out.rglob("*") if _.is_file())
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"PASS build_site: {len(rows)} packs · {sum(surfaces(r) for r in rows)} surfaces · "
          f"{n_pages} pages · {n_files} files · {size // 1024} KB → {out}")
    verify(out, rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "dist"))
    build(Path(ap.parse_args().out))

