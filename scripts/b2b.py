"""Offline, reversible screening. No provider requests or changes to raw receipts."""

import re, secrets, unicodedata
from collections import Counter
from urllib.parse import unquote, urlsplit
from provider import check

REMOVE = "建议删除"
REVIEW = "待判断"
KEEP = "建议保留"
WORD = "关键词"
SITE = "网站"
PAGE = "网址"
RULES = [
    (
        r"\b(?:jobs?|hiring|careers?|vacancies|salar(?:y|ies)|wages?|resumes?|internships?|apprenticeship|pay scale)\b|招聘|求职|工资|薪资",
        "求职或薪酬",
    ),
    (
        r"\b(?:stock price|stock forecast|stock market|stock ticker|share price|dividend|nyse|nasdaq|stock quote)\b|股价|股息|股票",
        "金融行情",
    ),
    (
        r"\b(?:porn|pornography|xxx|nsfw|hentai|erotica|fetish|sex|bdsm)\b|色情|成人视频",
        "成人内容或缩写歧义",
    ),
    (
        r"\b(?:cheat codes?|walkthrough|minecraft|roblox|steam game|gameplay|torrent|cracked software)\b|游戏攻略|破解版",
        "游戏、娱乐或盗版",
    ),
    (
        r"\b(?:log ?in|sign ?in|forgot password|reset password|privacy policy|terms of use|my account|shopping cart|checkout)\b|用户登录|隐私政策",
        "登录、结账或站点管理",
    ),
]
AMBIG = [
    (
        r"\b(?:what is|what does|how to|how does|definition|meaning|tutorials?|courses?|school|classes|training|wiki|guide|pdf|download|examples?|calculator|chart|comparison|vs)\b|教程|培训|是什么|对比|指南",
        "知识或工具需求，可能适合采购指南",
    ),
    (
        r"\b(?:hobby|hobbyist|diy|home use|coupon|retail|used|second hand|ebay|amazon|etsy|walmart|near me|free|for sale)\b|家用|二手|零售|免费",
        "零售、本地或个人需求，需核对客群",
    ),
    (
        r"\b(?:stock|reddit|youtube|facebook|forum|pinterest|blog|news)\b|论坛|新闻",
        "多义词、社区或资讯，需核实",
    ),
]
BUY = r"\b(?:manufacturers?|suppliers?|wholesale|oem|odm|rfq|quotes?|quotation|moq|distributors?|bulk|custom|factories|factory|fabrication|services?|tolerances?|specifications?)\b|定制|供应商|厂家|批发|询价|公差"
PLATFORMS = "amazon.com ebay.com etsy.com alibaba.com aliexpress.com made-in-china.com youtube.com facebook.com pinterest.com linkedin.com reddit.com wikipedia.org indeed.com glassdoor.com tiktok.com".split()


def norm(v):
    return " ".join(unicodedata.normalize("NFKC", v).casefold().split())


def domain(v):
    return v.lower().strip(".").removeprefix("www.")


def marker(kind, value):
    return (
        kind
        + "|"
        + (norm(value) if kind == WORD else domain(value) if kind == SITE else value)
    )


def entities(kind, target, row):
    if kind == "ideas":
        return [(WORD, row[0])]
    if kind == "serp":
        return [(SITE, row[1]), (PAGE, row[2])]
    if kind == "competitors":
        return [(SITE, row[0])]
    if kind == "overview":
        return [(SITE, target)]
    if kind == "pages":
        return [(PAGE, row[0])]
    return [(WORD, row[0]), (PAGE, row[3])]


def excluded(s, kind, target, row):
    gone = s.get("excluded", {})
    if not gone:
        return False
    if kind == "serp" and marker(WORD, target) in gone:
        return True
    if kind not in ("ideas", "serp") and marker(SITE, target) in gone:
        return True
    return any(marker(k, v) in gone for k, v in entities(kind, target, row))


def chosen(s):
    return [
        v
        for v in s["steps"][4]["input"]["sites"]
        if marker(SITE, v) not in s.get("excluded", {})
    ]


def seed_terms(s):
    return [
        v
        for v in s["steps"][1]["input"]["terms"]
        if marker(WORD, v) not in s.get("excluded", {})
    ]


def validate_rules(obj):
    check(
        type(obj) == dict and set(obj) <= {"protect", "exclude"},
        "筛选规则仅支持 protect 和 exclude。",
    )
    for values in obj.values():
        check(
            type(values) == list
            and all(
                type(v) == str
                and 0 < len(v.strip()) <= 100
                and "semrtkn-" not in v.lower()
                for v in values
            ),
            "规则应为非空短语列表。",
        )
    return obj


def classify(kind, value, rules):
    text = norm(unquote(value) if kind == PAGE else value)
    text = re.sub(r"[\W_]+", " ", text).strip()
    for group in ("protect", "exclude"):
        for word in rules.get(group, []):
            fragment = re.sub(r"[\W_]+", " ", norm(word)).strip()
            if fragment and (" " + fragment + " ") in (" " + text + " "):
                return (
                    (KEEP, "用户指定保留 · " + word)
                    if group == "protect"
                    else (REMOVE, "业务排除短语 · " + word)
                )
    if kind == SITE:
        host = domain(value)
        if any(host == d or host.endswith("." + d) for d in PLATFORMS):
            return REVIEW, "平台、社区或招聘网站，核对是否为直接同行"
    if kind == PAGE:
        text = re.sub(r"[\W_]+", " ", norm(unquote(urlsplit(value).path))).strip()
    buy = re.search(BUY, text)
    for pattern, why in RULES:
        if re.search(pattern, text):
            if buy and kind == WORD and why not in ("成人内容或缩写歧义", "金融行情"):
                return REVIEW, why + "，同时含采购或技术词"
            return REMOVE, why
    for pattern, why in AMBIG:
        if re.search(pattern, text):
            return REVIEW, why
    if buy:
        return KEEP, "含采购、定制或工程需求信号"
    return KEEP, "未命中排除规则，业务相关性仍需核对"


def collect(s, at):
    found = {}

    def add(kind, value, source):
        key = marker(kind, value)
        if not value or key in s.get("excluded", {}):
            return
        if key in found:
            found[key]["count"] += 1
            return
        grade, why = classify(kind, value, s.get("rules", {}))
        if key in s.get("retained", {}) and grade == REMOVE:
            grade, why = REVIEW, "上轮已保留 · " + why
        found[key] = dict(
            kind=kind, value=value, source=source, level=grade, reason=why, count=1
        )

    if at in (2, 8):
        for v in seed_terms(s):
            add(WORD, v, "二级种子词")
    if at in (5, 6, 7, 8):
        for v in chosen(s):
            add(SITE, v, "已选同行")
    for bill in s["bills"]:
        if at != 8 and bill["step"] != at:
            continue
        kind, target, _ = bill["job"]
        for row in bill["data"]:
            if excluded(s, kind, target, row):
                continue
            for k, v in entities(kind, target, row):
                add(k, v, target)
    # A previously kept candidate can be reconsidered at the final review.
    result = sorted(
        found.values(), key=lambda r: [REMOVE, REVIEW, KEEP].index(r["level"])
    )
    for n, r in enumerate(result, 1):
        r["id"] = n
    return result


def open_gate(s, at):
    if at > 8:
        return
    s["screen"] = {"at": at, "ticket": secrets.token_hex(8), "phase": "ask"}
    if s.get("b2b") == "on":
        scan(s, s["screen"]["ticket"])


def gate(s, ticket, phase=None):
    item = s.get("screen")
    check(
        item
        and not s.get("pending")
        and not s.get("hold")
        and secrets.compare_digest(ticket, item["ticket"])
        and (not phase or item["phase"] == phase),
        "筛选状态或编号已变化，请重新查看 status。",
    )
    return item


def scan(s, ticket):
    item = gate(s, ticket, "ask")
    candidates = collect(s, item["at"])
    item.update(phase="review", ticket=secrets.token_hex(8), items=candidates)


def resolve(s, ticket, decision, ids=()):
    item = gate(s, ticket, "ask" if decision == "skip" else "review")
    check(decision in ("skip", "keep", "suggested", "pick"), "无效筛选决定。")
    items = item.get("items", [])
    if decision == "pick":
        check(
            ids
            and len(set(ids)) == len(ids)
            and all(1 <= i <= len(items) for i in ids),
            "请核对本轮编号。",
        )
        selected = [items[i - 1] for i in ids]
    else:
        check(not ids, "只有 pick 接受编号。")
        selected = [
            r for r in items if decision == "suggested" and r["level"] == REMOVE
        ]
    gone = {**s.get("excluded", {})}
    for r in selected:
        gone[marker(r["kind"], r["value"])] = item["at"]
    trial = {**s, "excluded": gone}
    if selected or item["at"] == 8:

        def available(kind, site=None):
            return any(
                not excluded(trial, k, t, v)
                for b in s["bills"]
                for k, t, _ in [b["job"]]
                if k == kind and (site is None or t == site)
                for v in b["data"]
            )

        check(available("ideas"), "剔除后将没有可用关键词。请调整勾选或暂停。")
        if item["at"] == 1:
            check(
                any(
                    norm(row[0]) != norm(s["seed"])
                    and not excluded(trial, "ideas", s["seed"], row)
                    for b in s["bills"]
                    if b["step"] == 1
                    for row in b["data"]
                ),
                "没有可用二级词，请调整选择或暂停。",
            )
        if item["at"] == 2:
            check(seed_terms(trial), "没有可用的二级词，请调整或暂停。")
        if item["at"] == 4:
            check(available("serp"), "剔除后无候选网站，请调整或暂停。")
        if item["at"] >= 5:
            check(chosen(trial), "剔除后无选中网站，请调整或暂停。")
            for site in chosen(trial):
                for n, k in [(6, "rank"), (7, "pages")]:
                    if item["at"] >= n:
                        check(
                            available(k, site),
                            f"剔除后 {site} 的报表将为空，请调整或暂停。",
                        )
    for r in items:
        if r["level"] == REMOVE and marker(r["kind"], r["value"]) not in gone:
            s.setdefault("retained", {})[marker(r["kind"], r["value"])] = item["at"]
    s["excluded"] = gone
    s.setdefault("screen_log", []).append(
        dict(at=item["at"], action=decision, total=len(items), removed=selected)
    )
    s.pop("screen")
    if item["at"] == 7:
        open_gate(s, 8)


def status(s):
    item = s.get("screen")
    if not item:
        return {}
    at = item["at"]
    result = {
        "筛选步骤": at,
        "筛选确认码": item["ticket"],
        "筛选消耗": 0,
        "筛选阶段": item["phase"],
    }
    if item["phase"] == "ask":
        result["状态"] = (
            f"第 {at} 步 · 是否执行 B2B 筛选？本地分析 0 单位，也可以跳过。"
        )
    else:
        items = item["items"]
        counts = Counter(r["level"] for r in items)
        result["状态"] = f"第 {at} 步 · 等待确认剔除范围。默认全部保留，尚未删除。"
        result["筛选统计"] = {k: counts[k] for k in (REMOVE, REVIEW, KEEP)}
        result["疑似无关示例"] = [r for r in items if r["level"] != KEEP][:8]
        result["完整复核表"] = f"复核/{at}-B2B筛选.html"
    return result


def render(s, root, summary):
    import json, html

    path = root / summary["完整复核表"]
    path.parent.mkdir(exist_ok=True, parents=True)
    item = s["screen"]
    entries = json.dumps(
        item["items"], ensure_ascii=False, separators=(",", ":")
    ).replace("<", r"\u003c")
    notice = f"账户余额 {summary['余额']} · {summary['余额依据']}　｜　任务预算剩余 {summary['任务预算剩余']}"
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="UserFacing" content="true">
<title>群鱼 SEO · B2B 筛选复核</title>
<style>
*{box-sizing:border-box}body{background:#f6f8fa;color:#152a3b;margin:0;font:15px/1.6 system-ui,sans-serif}main{max-width:1120px;margin:auto;padding:30px 16px}
header,footer,.line{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}small,p{color:#536374}h1{font-size:clamp(23px,4vw,32px);margin:10px 0}p{margin:7px 0}section{background:white;border:1px solid #d9e1ec;margin:15px 0;padding:16px;border-radius:14px}
button,input,select,textarea{font:inherit;color:inherit;padding:7px 11px;border:1px solid #ccd6de;border-radius:8px;background:white;max-width:100%}
button{cursor:pointer}button:hover{border-color:#1b58a9}button:disabled{opacity:.45;cursor:auto}#search{flex:auto;min-width:100px}textarea{width:100%;margin:8px 0}#suggest{color:white;background:#2154a1;border-color:#2154a1}
.row{display:grid;grid-template-columns:75px minmax(0,1.3fr) minmax(0,1fr);gap:10px;border-bottom:1px solid #e5ebf0;padding:12px 0;overflow-wrap:anywhere;cursor:pointer}.row:hover{background:#fafcff}.row:has(:checked){background:#fff6ed}
input[type=checkbox]{accent-color:#2557a8;width:17px;height:17px}strong{display:block}em{font-style:normal;font-size:13px;background:#e7f3ed;color:#226249;padding:3px 7px;border-radius:5px}.bad{background:#fff0eb;color:#a93d15}.maybe{background:#fff5d9;color:#855613}footer{margin-top:12px}#total{color:#214f91;font-weight:600}
@media(max-width:620px){main{padding:16px 10px}section{padding:12px}.row{grid-template-columns:58px minmax(0,1fr)}.row div:last-child{grid-column:2}button,select{font-size:14px}}
</style>
<main><header><small>群鱼 SEO / 第 @STAGE@ 步</small><small>离线筛选 · 0 单位</small></header>
<h1>哪些内容与 B2B 建站无关？</h1>
<p>@NOTICE@</p><p id="total"></p>
<section>
<div class="line"><button id="suggest">勾选全部建议删除项</button><button id="clear">清空勾选</button><strong id="picked"></strong></div>
<p>勾选只生成意见，须回到对话确认。按任务内的完整词、域名或网址剔除，可能影响多个站点或多张表。不会退回已用额度。已决定的历史页面仅供查阅。</p>
<textarea id="answer" rows="2" aria-label="反馈文字" readonly></textarea><small>请将上方意见发给助手。继续查询前还会单独确认范围和费用。</small>
</section><section>
<div class="line"><input type="search" id="search" placeholder="查原词、网址、来源或理由" aria-label="搜索"><select id="level" aria-label="建议"><option value="">所有建议</option><option>建议删除</option><option>待判断</option><option>建议保留</option></select><select id="kind" aria-label="类型"><option value="">全部类型</option><option>关键词</option><option>网站</option><option>网址</option></select><label><input type="checkbox" id="only">仅勾选</label></div>
<div id="list"></div><footer><button id="prev">上一页</button><span id="where"></span><button id="next">下一页</button></footer></section>
</main><script>
const data=@DATA@, $=id=>document.getElementById(id),selected=new Set(),per=30;
let page=0;
$('total').textContent='共 '+data.length+' 项　'+['建议删除','待判断','建议保留'].map(x=>x+' '+data.filter(r=>r.level===x).length).join('　');
function note(){
 $('picked').textContent='已勾选 '+selected.size+' 项';
 $('answer').value='第 @STAGE@ 步筛选（@REF@），'+(selected.size?'我确认剔除编号 '+[...selected].sort((a,b)=>a-b).join('、')+'，其余保留。':'全部保留。');
}
function elem(tag,text){let n=document.createElement(tag);n.textContent=text;return n}
function show(){
 const q=$('search').value.trim().toLowerCase(),rs=data.filter(r=>(!$('level').value||$('level').value===r.level)&&(!$('kind').value||$('kind').value===r.kind)&&(!$('only').checked||selected.has(r.id))&&[r.value,r.reason,r.source].join(' ').toLowerCase().includes(q));
 const pages=Math.max(1,Math.ceil(rs.length/per));page=Math.min(pages-1,Math.max(0,page));$('list').replaceChildren();
 for(const r of rs.slice(page*per,(page+1)*per)){
  let row=elem('label',''),left=elem('div',''),cb=document.createElement('input'),mid=elem('div',''),right=elem('div',''),badge=elem('em',r.level);
  row.className='row';cb.type='checkbox';cb.checked=selected.has(r.id);cb.onchange=()=>{if(cb.checked)selected.add(r.id);else selected.delete(r.id);if($('only').checked)show();else note()};
  left.append(cb,' '+r.id);mid.append(elem('strong',r.value),elem('small',r.kind+' · 来源示例 '+r.source+' · 出现 '+r.count+' 次'));badge.className=r.level==='建议删除'?'bad':r.level==='待判断'?'maybe':'';
  right.append(badge,elem('div',r.reason));row.append(left,mid,right);$('list').append(row)
 }
 $('where').textContent=rs.length+' 项 · '+(page+1)+' / '+pages;$('prev').disabled=!page;$('next').disabled=page===pages-1;note()
}
$('suggest').onclick=()=>{data.filter(r=>r.level==='建议删除').forEach(r=>selected.add(r.id));show()};
$('clear').onclick=()=>{selected.clear();show()};$('prev').onclick=()=>{page--;show()};$('next').onclick=()=>{page++;show()};
for(const id of ['search','kind','level','only'])$(id).oninput=()=>{page=0;show()};
show()</script></html>"""
    path.write_text(
        page.replace("@STAGE@", str(item["at"]))
        .replace("@REF@", item["ticket"][:8])
        .replace("@NOTICE@", html.escape(notice))
        .replace("@DATA@", entries),
        encoding="utf8",
    )
