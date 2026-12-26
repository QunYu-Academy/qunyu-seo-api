import argparse, asyncio, datetime, json, os, re, secrets, sys, tempfile, contextlib
from pathlib import Path
import provider as api
import b2b
from provider import check, Stop, SPECS
from reports import rows, domains, parse, export, preview, dashboard, NAMES


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextlib.contextmanager
def lock(path):
    with path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def positive(x):
    check(type(x) == int and 1 <= x <= 1000, "每次返回行数为 1 到 1000 的整数。")
    return x


def terms(a, source):
    check(
        type(a) == list
        and a
        and len(set(a)) == len(a)
        and all(type(t) == str and t in source for t in a),
        "请选择本轮结果中的非重复原词或域名。",
    )
    return a


def jobs(s, config):
    check(not s.get("screen"), "请先完成本步 B2B 筛选确认。")
    i = s["step"]
    check(1 <= i <= 8, "任务已交付。")
    keys = [
        {"limit"},
        {"terms"},
        {"limits"},
        {"terms", "limit"},
        {"sites", "overview", "competitors"},
        {"limit"},
        {"limit"},
        set(),
    ][i - 1]
    check(type(config) == dict and set(config) == keys, "请核对本步输入字段。")
    if i == 1:
        return [("ideas", s["seed"], positive(config["limit"]))]
    if i == 2:
        terms(
            config["terms"],
            {
                r[0]
                for _, r in rows(s, "ideas", step=1)
                if r[0].casefold() != s["seed"].casefold()
            },
        )
        return []
    if i == 3:
        limits = config["limits"]
        check(
            type(limits) == dict and set(limits) <= set(b2b.seed_terms(s)),
            "只可对第 2 步确认的词拓展。",
        )
        return [("ideas", t, positive(n)) for t, n in limits.items()]
    if i == 4:
        return [
            ("serp", t, positive(config["limit"]))
            for t in terms(config["terms"], {r[0] for _, r in rows(s, "ideas")})
        ]
    if i == 5:
        sites = terms(config["sites"], domains(s))
        n = config["competitors"]
        check(
            type(config["overview"]) == bool and type(n) == int and 0 <= n <= 1000,
            "概览应为布尔值，额外对手数量须为 0 到 1000。",
        )
        result = []
        for t in sites:
            if config["overview"]:
                result.extend([("overview", t, 1), ("top", t, 1)])
            if n:
                result.append(("competitors", t, n))
        return result
    if i in (6, 7):
        return [
            ("rank" if i == 6 else "pages", t, positive(config["limit"]))
            for t in b2b.chosen(s)
        ]
    return []


def cost(job):
    return job[2] * SPECS[job[0]][1]


def spent(s):
    return sum(r["units"] for r in s["bills"])


def balance(s):
    return s["bills"][-1]["left"] if s["bills"] else s["opening"]


def checklimit(s, total):
    check(spent(s) + total <= s["budget"], "超出本任务预算，请缩减行数。")
    check(balance(s) is None or total <= balance(s), "超出最近可核余额，请缩减行数。")


def reconcile_interruption(s):
    if (
        not s.get("hold")
        and not s.get("pending")
        and any(b["step"] == s["step"] for b in s["bills"])
    ):
        s["hold"] = "上次在写入回执后中断。禁止重复提交，请核对已完成请求。"


def quote(s, maximum):
    left, budget = balance(s), s["budget"] - spent(s)

    def after(before):
        if before is None:
            return "未知"
        return before - maximum if before >= maximum else f"缺 {maximum - before:,}"

    def fmt(value):
        return f"{value:,}" if type(value) is int else value

    account_after, budget_after = after(left), after(budget)
    return {
        "本步最多消耗": maximum,
        "按上限执行后账户余额": account_after,
        "按上限执行后任务预算": budget_after,
        "选择后提示": (
            f"第 {s['step']} 步最多消耗 {maximum:,} 单位，尚未扣费。"
            f"按上限估算，账户余额 {fmt(left)} → {fmt(account_after)}，"
            f"任务预算 {budget:,} → {fmt(budget_after)}。"
        ),
    }


def summary(s):
    i = s["step"]
    plan = s.get("plan")
    last = (
        i
        if s.get("pending") or s.get("hold") or any(b["step"] == i for b in s["bills"])
        else i - 1
    )
    fee = sum(b["units"] for b in s["bills"] if b["step"] == last)
    left = balance(s)
    msg = (
        "已交付，等待验收"
        if i > 8
        else f"第 {i} 步 · {NAMES[i]} · " + ("等待确认" if plan else "等待制定方案")
    )
    if s.get("hold"):
        msg = "已停止 · " + s["hold"]
    if s.get("pending"):
        msg = "有未核账请求，禁止自动重试。以服务商查询日志核账。"
    basis = (
        ("最后回执 " + s["bills"][-1]["time"])
        if s["bills"]
        else ("用户提供的基准 " + s["started"] if left is not None else "尚无回执")
    )
    estimate = {}
    if not s.get("pending") and not s.get("hold"):
        if plan:
            estimate = quote(s, plan["max"])
        elif "over_limit" in s:
            estimate = quote(s, s["over_limit"])
            msg = f"第 {i} 步 · {NAMES[i]} · 额度不足，请调整选择或暂停"
    return {
        **estimate,
        "状态": msg,
        "已确认剔除总数": len(s.get("excluded", {})),
        **b2b.status(s),
        "对应扣费步骤": last,
        "本步实扣": f"{fee} 已知，另有待核" if s.get("pending") else fee,
        "累计实扣": f"{spent(s)} 已知，另有待核" if s.get("pending") else spent(s),
        "余额": left if left is not None else "未知",
        "余额依据": basis,
        "任务预算剩余": s["budget"] - spent(s) if not s.get("pending") else "待核",
        "待确认上限": (
            plan["max"] if plan and not (s.get("pending") or s.get("hold")) else 0
        ),
        "本步各请求返回行数": [
            len(r.get("data", [])) for r in s["bills"] if r["step"] == last
        ],
    }


def show(s, root):
    info = summary(s)
    dashboard(s, root, info)
    if s.get("screen_log"):
        entry = s["screen_log"][-1]
        info["最近筛选决定"] = {
            "步骤": entry["at"],
            "操作": entry["action"],
            "已剔除": len(entry["removed"]),
            "本次清单未勾选": (
                entry["total"] - len(entry["removed"])
                if entry["action"] != "skip"
                else "已跳过"
            ),
            "本地扣费": 0,
        }
    if s.get("plan") and not s.get("pending") and not s.get("hold"):
        info["等待单步确认"] = s["plan"]
    emit(info)


def prepare(s, config):
    check(not s.get("pending") and not s.get("hold"), "存在未结清步骤。")
    s["plan"] = None
    s.pop("over_limit", None)
    work = jobs(s, config)
    maximum = sum(map(cost, work))
    try:
        checklimit(s, maximum)
    except Stop:
        s["over_limit"] = maximum
        raise
    s["plan"] = {
        "number": s["step"],
        "input": config,
        "max": maximum,
        "ticket": secrets.token_hex(8),
        "time": now(),
    }


def record(s, job, d, key):
    u = d["metadata"]["usage"]
    paid = u["api_units"]
    left = u["api_units_left"]
    check(all(type(x) == int and x >= 0 for x in (paid, left)), "缺少有效扣费回执。")
    prior = balance(s)
    row = {"step": s["step"], "job": job, "time": now(), "units": paid, "left": left}
    s["bills"].append(row)
    s["pending"] = None
    s["hold"] = "回执已记账，数据格式或费用待复核。"
    data = d["data"]
    check(
        isinstance(data, str)
        and key not in data
        and "semrtkn-" not in data
        and "Authorization:" not in data,
        "拒绝保存敏感内容。",
    )
    row["data"] = parse(data, job)
    check(
        paid == len(row["data"]) * SPECS[job[0]][1] and paid <= cost(job),
        "单价或行数不匹配。",
    )
    if prior is not None and prior - paid != left:
        s["hold"] = "余额与上次记录不连续，请先核对其他扣费。"
        raise Stop(s["hold"])
    s["hold"] = None


async def execute(s, root, save, ticket):
    p = s.get("plan")
    check(
        p
        and not s.get("pending")
        and not s.get("hold")
        and p["number"] == s["step"]
        and secrets.compare_digest(ticket, p["ticket"]),
        "请先制定计划，并使用当步有效的确认码。",
    )
    i = s["step"]
    work = jobs(s, p["input"])
    check(sum(map(cost, work)) == p["max"], "价格变更，请重新计划。")
    checklimit(s, p["max"])
    if work:
        key = api.getkey()
        check(api.identity(key) == s["identity"], "密钥已更换，请单独开新任务。")
        async with api.connect(key) as session:
            await api.verify(session, work, s["db"])
            for job in work:
                checklimit(s, cost(job))
                s["pending"] = {"job": job, "time": now(), "reserve": cost(job)}
                save()
                answer = await session.call_tool(
                    "execute_report", arguments=api.args(job, s["db"])
                )
                record(s, job, api.content(answer), key)
                save()
                await asyncio.sleep(0.5)
        if i in (1, 4, 6, 7):
            empty = [b for b in s["bills"] if b["step"] == i and not b["data"]]
            if empty and (len(empty) == len(work) or i in (6, 7)):
                s["hold"] = "核心结果为空，已停止，不能当成完成。"
                save()
                raise Stop(s["hold"])
        if i == 4 and not domains(s):
            s["hold"] = "没有可核对的域名。"
            save()
            raise Stop(s["hold"])
    if i == 8:
        export(s, root)
    s["steps"].append(p)
    s["plan"] = None
    s["step"] += 1
    if i < 8:
        b2b.open_gate(s, i)
    save()
    preview(s, root)


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser()
    subs = ap.add_subparsers(dest="action", required=True)
    for action in (
        "key",
        "check",
        "init",
        "plan",
        "approve",
        "status",
        "cancel",
        "screen",
    ):
        cmd = subs.add_parser(action)
        if action in ("key", "check"):
            continue
        cmd.add_argument("folder", type=Path)
        if action == "init":
            cmd.add_argument("--seed", required=True)
            cmd.add_argument("--db", default="us")
            cmd.add_argument("--budget", type=int, required=True)
            cmd.add_argument("--balance", type=int)
            cmd.add_argument("--b2b", choices=("ask", "on"), default="ask")
            cmd.add_argument("--rules", type=Path)
        if action == "screen":
            cmd.add_argument("ticket")
            cmd.add_argument(
                "decision", choices=["run", "skip", "keep", "suggested", "pick"]
            )
            cmd.add_argument("ids", nargs="*", type=int)
        if action == "plan":
            cmd.add_argument("file", type=Path)
        if action == "approve":
            cmd.add_argument("ticket")
    args = ap.parse_args()
    if args.action == "key":
        return api.configure()
    if args.action == "check":
        return print(
            "本机已配置，尚未联网。" if api.getkey() else "请在本机安全录入 API Key。"
        )
    root = args.folder.resolve()
    path = root / ".progress.json"
    if args.action == "init":
        key = api.getkey()
        identity = api.identity(key)
        seed = args.seed.strip()
        check(
            seed
            and len(seed) <= 150
            and key not in seed
            and "semrtkn-" not in seed.lower()
            and re.fullmatch("[a-z]{2}", args.db)
            and args.budget > 0
            and (args.balance is None or args.balance >= 0),
            "请核对初始词、市场、预算和余额。",
        )
        rules = b2b.validate_rules(read(args.rules) if args.rules else {})
        check(key not in json.dumps(rules, ensure_ascii=False), "请勿把密钥写入规则。")
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        write(
            path,
            dict(
                seed=seed,
                b2b=args.b2b,
                rules=rules,
                db=args.db,
                identity=identity,
                budget=args.budget,
                opening=args.balance,
                started=now(),
                step=1,
                plan=None,
                bills=[],
                steps=[],
            ),
        )
    check(path.is_file(), "请指定已初始化的任务。")
    with lock(root / ".lock"):
        s = read(path)
        reconcile_interruption(s)

        def save():
            write(path, s)

        try:
            if args.action == "screen":
                if args.decision == "run":
                    check(not args.ids, "分析阶段不接受删除编号。")
                    b2b.scan(s, args.ticket)
                else:
                    b2b.resolve(s, args.ticket, args.decision, args.ids)
                save()
                preview(s, root)
            elif args.action == "plan":
                check(not s.get("pending") and not s.get("hold"), "请先核账。")
                s["plan"] = None
                s.pop("over_limit", None)
                save()
                try:
                    prepare(s, read(args.file))
                finally:
                    save()
            elif args.action == "cancel":
                check(not s.get("pending") and not s.get("hold"), "请先核账。")
                s["plan"] = None
                s.pop("over_limit", None)
                save()
            elif args.action == "approve":
                try:
                    asyncio.run(execute(s, root, save, args.ticket))
                except BaseException:
                    if s.get("plan") and not s.get("hold") and not s.get("pending"):
                        if any(b["step"] == s["step"] for b in s["bills"]):
                            s["hold"] = "部分请求已返回，先核对现有回执。"
                        else:
                            s["plan"] = None
                    save()
                    raise
        finally:
            show(s, root)


if __name__ == "__main__":
    try:
        main()
    except Stop as ex:
        sys.exit(str(ex))
    except FileExistsError:
        sys.exit("已存在同名目录，请使用 status 恢复或换一个新目录。")
    except BaseException as ex:
        if isinstance(ex, SystemExit):
            raise
        sys.exit(
            type(ex).__name__
            + " · 操作已停止。请核对运行环境、输入与本步回执，不要自动重试。"
        )
