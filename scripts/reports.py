import csv, io, re, json, html, collections, tempfile, os
from pathlib import Path
from urllib.parse import urlsplit
from provider import SPECS, check
import b2b

DIRS = [
    "01 产品种子词拓词表",
    "02 同行网站名单",
    "03 竞品排名关键词",
    "04 竞品 Top Pages",
]
NAMES = [
    "准备",
    "初次拓词",
    "提取种子词",
    "二次拓词",
    "关键词找同行",
    "筛选同行",
    "排名关键词",
    "热门页面",
    "整理交付",
]


def rows(s, kind, site=None, step=None):
    for r in s["bills"]:
        k, target, _ = r["job"]
        if (
            kind == k
            and (site is None or target == site)
            and (step is None or r["step"] == step)
        ):
            for row in r.get("data", []):
                if not b2b.excluded(s, k, target, row):
                    yield target, row


def domains(s):
    grouped = {}
    for term, (pos, domain, url) in rows(s, "serp"):
        dom = domain.lower().strip(".").removeprefix("www.")
        if (
            not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z0-9-]+", dom)
            or len(dom) > 240
            or not pos.isdigit()
        ):
            continue
        host = urlsplit(url).hostname or ""
        if host != dom and not host.endswith("." + dom):
            continue
        terms = grouped.setdefault(dom, {})
        if term not in terms or int(pos) < terms[term][0]:
            terms[term] = (int(pos), url)
    return dict(
        sorted(grouped.items(), key=lambda x: (-len(x[1]), min(x[1].values())[0], x[0]))
    )


def parse(data, job):
    kind, target, n = job
    r = list(csv.reader(io.StringIO(data), delimiter=";"))
    if not r:
        return []
    head, *body = r
    cols = SPECS[kind][2].split()
    check(
        len(body) <= n
        and len(head) == len(cols)
        and all(len(row) == len(head) for row in body),
        "返回列数或行数异常。",
    )
    if kind == "serp":
        names = [t.lower().strip() for t in head]
        check(set(names) == set(cols), "自然排名字段不匹配。")
        body = [[row[names.index(c)] for c in cols] for row in body]
    if kind in ("rank", "pages", "top"):
        for row in body:
            host = urlsplit(row[0 if kind == "pages" else 3]).hostname or ""
            check(host == target or host.endswith("." + target), "结果域名不符。")
    return body


def safe(x):
    return (
        "'" + x
        if isinstance(x, str)
        and re.match(r"^\s*[=+@-]", x)
        and not re.fullmatch(r"-?\d+(\.\d+)?", x)
        else x
    )


def table(path, head, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        for r in values:
            check(len(r) == len(head), "导出列数不一致。")
            w.writerow([safe(x) for x in r])


def intent(s):
    return " ".join(
        {"0": "C", "1": "I", "2": "N", "3": "T"}.get(z.strip(), z.strip())
        for z in s.split(",")
    )


def preview(s, root):
    p = root / "复核"
    if s.get("screen_log"):
        table(
            p / "已确认剔除.csv",
            ["步骤", "类别", "对象", "理由", "来源"],
            (
                [e["at"], v["kind"], v["value"], v["reason"], v["source"]]
                for e in s["screen_log"]
                for v in e["removed"]
            ),
        )

    for n in (1, 3):
        if s["step"] > n:
            table(
                p / f"{n}-拓词.csv",
                ["来源词", "关键词", "月搜索量", "KD", "CPC", "意图", "竞争", "结果数"],
                ([t] + r for t, r in rows(s, "ideas", step=n)),
            )
    if s["step"] > 4:
        table(
            p / "4-候选网站.csv",
            ["域名", "覆盖词数", "最佳排名", "关键词", "网址"],
            (
                [
                    d,
                    len(v),
                    min(v.values())[0],
                    "\n".join(v),
                    "\n".join(u for _, u in v.values()),
                ]
                for d, v in domains(s).items()
            ),
        )
    for n, k, h in [
        (5, "overview", "域名 自然关键词 自然流量 流量成本 付费关键词"),
        (5, "top", "关键词 排名 搜索量 URL 流量 占比 意图"),
        (5, "competitors", "竞品 竞争程度 共同词 自然词 自然流量 成本 付费词"),
        (
            6,
            "rank",
            "关键词 排名 月搜索量 URL 前次排名 变化 流量 占比 KD CPC 意图 时间 类型",
        ),
        (7, "pages", "URL 流量 占比 关键词 商业 信息 导航 交易 未知"),
    ]:
        if s["step"] > n and any(r["job"][0] == k for r in s["bills"]):
            table(
                p / f"{n}-{k}.csv",
                ["查询域名"] + h.split(),
                ([t] + v for t, v in rows(s, k)),
            )


def export(s, root):
    dest = root / "网站架构资料"
    check(not dest.exists(), "交付目录已存在，请核对，禁止覆盖。")
    tmp = Path(tempfile.mkdtemp(dir=root, prefix=".export-"))
    a, b, c, d = [tmp / x for x in DIRS]
    grouped = {}
    for term, (kw, v, kd, cpc, it, comp, num) in rows(s, "ideas"):
        row = grouped.setdefault(
            kw.casefold(), [kw, v, kd, cpc, intent(it), comp, num, []]
        )
        if (
            b2b.marker(b2b.WORD, term) not in s.get("excluded", {})
            and term not in row[-1]
        ):
            row[-1].append(term)
    label = "美国" if s["db"] == "us" else s["db"].upper()
    name = re.sub(r"[^\w -]", "_", s["seed"])[:48] + label + "关键词.csv"
    table(
        a / name,
        ["Keyword", "Volume", "KD", "CPC", "Intent", "Competition", "Results", "Seed"],
        (r[:-1] + [" | ".join(r[-1])] for r in grouped.values()),
    )
    chosen = b2b.chosen(s)
    traffic = {t: [v[2], v[1]] for t, v in rows(s, "overview")}
    tops = {t: v[0] for t, v in rows(s, "top")}
    extra = collections.defaultdict(list)
    for site, r in rows(s, "competitors"):
        extra[r[0]].append(site)
        traffic.setdefault(r[0], [r[4], r[3]])
    cand = domains(s)
    peers = []
    for host in dict.fromkeys(list(chosen) + list(cand) + list(extra)):
        terms = cand.get(host, {})
        peers.append(
            [
                host,
                *traffic.get(host, ["", ""]),
                tops.get(host, ""),
                "",
                "已选" if host in chosen else "候选",
                " / ".join(extra[host]),
                len(terms),
                "\n".join(terms),
                "\n".join(str(v[0]) for v in terms.values()),
                "\n".join(v[1] for v in terms.values()),
            ]
        )
    table(
        b / "同行网站名单.csv",
        [
            "Website",
            label + " Traffic",
            "Keywords",
            "Top keyword",
            "Business",
            "分组",
            "被哪些站的竞品报表列出",
            "覆盖查询词数",
            "查询词",
            "最佳排名",
            "对应页面",
        ],
        peers,
    )
    for site in chosen:
        bykw = {}
        pages = collections.defaultdict(list)
        for _, r in rows(s, "rank", site):
            kw, pos, vol, url = r[:4]
            links = bykw.setdefault(kw, (vol, {}))[1]
            links.setdefault(url, []).append(pos)
            pages[url].append(r)
        table(
            c / (site + ".csv"),
            [
                "关键词",
                "月搜索量（页面显示）",
                "网址数",
                "所有网址（每行一个）",
                "对应排名（与网址逐行对齐）",
            ],
            (
                [
                    k,
                    v,
                    len(u),
                    "\n".join(u),
                    "\n".join(", ".join(x) for x in u.values()),
                ]
                for k, (v, u) in bykw.items()
            ),
        )
        output = []
        for _, (url, t, share, n, *_) in rows(s, "pages", site):
            hits = pages[url]
            best = (
                min(
                    hits,
                    key=lambda x: (-float(x[6] or 0), int(x[1]), -float(x[2] or 0)),
                )
                if hits
                else None
            )
            output.append(
                ["Google", url, t, "", share, n, "", "", "", ""]
                + ([best[0], best[1], intent(best[10])] if best else ["", "", ""])
            )
        table(
            d / (site + ".csv"),
            [
                "来源",
                "URL",
                "流量",
                "流量变化",
                "流量 (%)",
                "关键词",
                "大型语言模型提示",
                "引荐域名",
                "主要关键词",
                "意图",
                "样本内最高流量词",
                "该词排名",
                "该词意图",
            ],
            output,
        )
    check(len(list(tmp.glob("*/*.csv"))) == 2 + 2 * len(chosen), "交付文件数异常。")
    tmp.rename(dest)


def dashboard(s, root, summary):
    esc = lambda v: html.escape(str(v))
    review = ""
    if "完整复核表" in summary:
        review = (
            '<p><a href="'
            + esc(summary["完整复核表"])
            + '">查看 B2B 筛选清单与理由</a>　'
            + esc(" · ".join(f"{k} {v}" for k, v in summary["筛选统计"].items()))
            + "</p>"
        )
        b2b.render(s, root, summary)

    labels = {
        "余额": "最近已知账户余额",
        "任务预算剩余": "任务预算剩余",
        "累计实扣": "累计实扣",
    }
    if "选择后提示" in summary:
        labels.update(
            {
                "本步最多消耗": "本步最多消耗",
                "按上限执行后账户余额": "预计账户余额",
                "按上限执行后任务预算": "预计任务预算",
            }
        )
    elif summary["对应扣费步骤"]:
        labels["本步实扣"] = f'第 {summary["对应扣费步骤"]} 步实扣'
    cards = "".join(
        "<div>"
        + esc(label)
        + "<b>"
        + esc(f"{summary[k]:,}" if type(summary[k]) is int else summary[k])
        + "</b></div>"
        for k, label in labels.items()
    )
    details = ""
    for i, step in enumerate(s["steps"] + ([s["plan"]] if s.get("plan") else []), 1):
        bills = [r for r in s["bills"] if r["step"] == i]
        fee = sum(r["units"] for r in bills)
        state = (
            "已完成"
            if i < s["step"]
            else ("待核账" if s.get("pending") or s.get("hold") else "待确认")
        )
        text = f'{i}　{NAMES[i]} · {state}　上限 {step["max"]}　已入账 {fee}'
        entries = "".join(
            "<tr>"
            + "".join(
                "<td>" + esc(z) + "</td>"
                for z in [
                    r["job"][1],
                    r["job"][0],
                    len(r.get("data", [])),
                    r["units"],
                    r["left"],
                    r["time"],
                ]
            )
            + "</tr>"
            for r in bills
        )
        details += (
            "<details "
            + ("open" if i == s["step"] else "")
            + "><summary>"
            + esc(text)
            + "</summary><pre>"
            + esc(json.dumps(step["input"], ensure_ascii=False, indent=1))
            + "</pre>"
            + (
                '<div class="scroll"><table><tr><th>目标</th><th>报表</th><th>行数</th><th>实扣</th><th>回执余额</th><th>时间</th></tr>'
                + entries
                + "</table></div>"
                if bills
                else ""
            )
            + "</details>"
        )
    (root / "进度与额度.html").write_text(
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="UserFacing" content="true"><meta name="viewport" content="width=device-width,initial-scale=1"><title>群鱼 SEO · 进度与额度</title><style>body{margin:36px auto;padding:0 16px;max-width:920px;font:15px/1.7 system-ui;color:#16283f;background:#f5f7fa}section{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}@media(max-width:620px){section{grid-template-columns:repeat(2,minmax(0,1fr))}body{margin:16px auto}}section div,details{background:white;border:1px solid #dbe3ef;padding:14px;border-radius:12px;min-width:0;overflow-wrap:anywhere}b{display:block;font-size:22px;color:#145bad}summary{cursor:pointer;font-weight:600}details{margin:10px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere}.scroll{overflow:auto}table{width:100%;white-space:nowrap;text-align:left}td,th{border-bottom:1px solid #edf1f5;padding:6px}small{color:#455d74}</style><h1>群鱼 SEO · """
        + esc(s["seed"])
        + " / "
        + esc(s["db"].upper())
        + "</h1><section>"
        + cards
        + "</section><p>"
        + esc(summary["状态"])
        + " · "
        + esc(summary["余额依据"])
        + "</p>"
        + (
            "<p>" + esc(summary["选择后提示"]) + "</p>"
            if "选择后提示" in summary
            else ""
        )
        + "<small>单位为 Semrush API units。点击展开每步参数与逐笔回执。仅供查看，请在对话中确认下一步。</small>"
        + review
        + details
        + "</html>",
        encoding="utf8",
    )
