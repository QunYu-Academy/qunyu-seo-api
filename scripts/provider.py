"""Personal Semrush API key, official endpoint. No Codex plugin or browser."""

import logging, os, hashlib, getpass, sys, contextlib, json

logging.disable(logging.CRITICAL)
SERVICE = "Codex Semrush API (semrush_key)"
USER = "default"
ENDPOINT = "https://mcp.semrush.com/v2/mcp"


def check(ok, reason):
    if not ok:
        raise Stop(reason)


class Stop(Exception):
    pass


def getkey():
    if os.getenv("SEMRUSH_API_KEY"):
        return os.environ["SEMRUSH_API_KEY"].strip()
    from keyring import get_password

    return get_password(SERVICE, USER) or ""


def configure():
    check(sys.stdin.isatty(), "请在本机终端的隐藏输入框录入。")
    check(not os.getenv("SEMRUSH_API_KEY"), "正在使用环境变量，请先在本机取消其设置。")
    import keyring

    backend = keyring.get_keyring()
    check(
        backend.__class__.__module__.split(".")[-1]
        in ("macOS", "Windows", "SecretService", "kwallet"),
        "请使用系统密钥库，或通过安全环境配置 SEMRUSH_API_KEY。",
    )
    if getkey():
        check(
            input("这会替换现有 semrush_key 共用凭据。输入 YES 继续，回车取消。")
            == "YES",
            "已取消",
        )
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass("Semrush API Key（输入不显示，回车保存） ").strip()
    check(
        len(value) >= 16 and value.isascii() and not any(c.isspace() for c in value),
        "未保存，请核对格式。",
    )
    keyring.set_password(SERVICE, USER, value)
    check(getkey() == value, "未通过钥匙串回读。")
    print("已保存并核对本机凭据。未调用付费报表。")


def identity(key):
    check(key, "尚未配置个人 API Key。请在本机安全录入。")
    return hashlib.sha256(key.encode()).hexdigest()


SPECS = {
    "ideas": (
        "phrase_fullsearch",
        20,
        "keyword volume keyword_difficulty cpc intent competitive_density results",
        "volume_desc",
    ),
    "serp": ("phrase_organic", 10, "position domain url", ""),
    "overview": (
        "domain_rank",
        10,
        "domain organic_keywords organic_traffic organic_traffic_cost paid_keywords",
        "",
    ),
    "top": (
        "resource_organic",
        10,
        "keyword position volume url traffic traffic_share intent",
        "traffic_desc",
    ),
    "competitors": (
        "domain_organic_organic",
        40,
        "domain competition_level common_keywords organic_keywords organic_traffic organic_traffic_cost paid_keywords",
        "competition_level_desc",
    ),
    "rank": (
        "resource_organic",
        10,
        "keyword position volume url previous_position position_difference traffic traffic_share keyword_difficulty cpc intent timestamp position_type",
        "volume_desc",
    ),
    "pages": (
        "resource_organic_unique",
        10,
        "url traffic traffic_share keywords_count positions_intent_commercial positions_intent_informational positions_intent_navigational positions_intent_transactional positions_intent_unknown",
        "traffic_desc",
    ),
}


def args(job, db):
    kind, target, count = job
    report, _, cols, order = SPECS[kind]
    p = dict(database=db, export_columns=cols.split())
    p["phrase" if kind in ("ideas", "serp") else "target"] = target
    if kind != "overview":
        p["display_limit"] = count
    if order:
        p["display_sort"] = order
    if kind in ("serp", "rank", "top"):
        p["display_positions_type"] = "organic"
    return dict(report=report, params=p)


def content(r):
    check(not r.isError, "接口返回错误，请核账。")
    d = r.structuredContent or "\n".join(getattr(z, "text", "") for z in r.content)
    return json.loads(d) if isinstance(d, str) else d


@contextlib.asynccontextmanager
async def connect(key):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with httpx.AsyncClient(
        headers={"Authorization": "Apikey " + key},
        follow_redirects=False,
        timeout=httpx.Timeout(45, read=310),
    ) as client, streamable_http_client(ENDPOINT, http_client=client) as (
        r,
        w,
        _,
    ), ClientSession(
        r, w
    ) as s:
        await s.initialize()
        yield s


async def verify(s, jobs, db):
    done = {}
    for job in jobs:
        a = args(job, db)
        report = a["report"]
        if report not in done:
            d = content(
                await s.call_tool("get_report_schema", arguments={"report": report})
            )
            done[report] = d
        d = done[report]
        price = d["price"]
        p = d["parameters"]
        check(
            d.get("available", True)
            and price["api_unit"] == SPECS[job[0]][1]
            and price["per_api_unit"] == "per_line"
            and price["api_unit_type"] == "basic",
            "报表不可用或单价变化，请重新评估。",
        )
        for name, v in a["params"].items():
            check(name in p, "接口参数已变动。")
            attr = p[name]
            if name == "export_columns":
                check(set(v) <= set(attr["items"]["enum"]), "报表字段已变化。")
            elif "enum" in attr:
                check(v in attr["enum"], "市场或筛选条件不可用。")
            if name == "display_limit":
                check(0 < v <= attr.get("maximum", 1000), "行数超过接口上限。")
