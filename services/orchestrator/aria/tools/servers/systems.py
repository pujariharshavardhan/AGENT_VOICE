"""Systems servers: tickets, sandbox (analysis + governed views), devices, files, browser."""
from __future__ import annotations

from collections import Counter

from sqlalchemy import func, select

from ...db import HomeState, Ticket, as_utc, db
from .base import ToolContext, ToolError, ToolResult, quarter_bounds, tool


def _tickets(quarter: str, ctx: ToolContext, project: str | None = None, priority: str | None = None,
             status: str = "any") -> tuple[list[Ticket], str]:
    start, end, label = quarter_bounds(quarter, ctx.now())
    with db() as s:
        stmt = select(Ticket).where(Ticket.created_at >= as_utc(start), Ticket.created_at < as_utc(end))
        if project:
            stmt = stmt.where(Ticket.project == project)
        if priority:
            stmt = stmt.where(Ticket.priority == priority)
        if status and status != "any":
            stmt = stmt.where(Ticket.status == status)
        return list(s.execute(stmt).scalars().all()), label


@tool("tickets.query")
async def tickets_query(args, ctx: ToolContext) -> ToolResult:
    rows, label = _tickets(args.get("quarter", "last"), ctx, args.get("project"), args.get("priority"),
                           args.get("status", "any"))
    sample = [{"id": t.id, "title": t.title, "category": t.category, "priority": t.priority, "status": t.status,
               "service": t.service} for t in rows[:20]]
    return ToolResult(summary=f"{len(rows)} rows · {label}", data={"count": len(rows), "period": label, "rows": sample})


@tool("tickets.create_issue")
async def tickets_create(args, ctx: ToolContext) -> ToolResult:
    with db() as s:
        n = s.execute(select(func.count()).select_from(Ticket).where(Ticket.project == args["project_key"])).scalar_one()
        key = f"{args['project_key']}-{1000 + n + 1}"
        s.add(Ticket(id=key, project=args["project_key"], title=args["title"], category="new", priority="P3",
                     status="open", service="", created_at=as_utc(ctx.now())))
    return ToolResult(summary=f"created {key}", data={"issue_key": key, "url": f"aria://tickets/{key}"},
                      episode=f"Created ticket {key}: {args['title']}", compensation={"issue_key": key})


@tool("tickets.delete_issue")
async def tickets_delete(args, ctx: ToolContext) -> ToolResult:
    with db() as s:
        t = s.get(Ticket, args["issue_key"])
        if not t:
            raise ToolError("ticket not found")
        s.delete(t)
    return ToolResult(summary=f"deleted {args['issue_key']}", data={"deleted": True},
                      episode=f"Deleted ticket {args['issue_key']}")


@tool("analysis.run")
async def analysis_run(args, ctx: ToolContext) -> ToolResult:
    """Sandboxed analysis over a governed read-only view. Returns an artefact (table + chart spec), not prose."""
    rows, label = _tickets(args.get("quarter", "last"), ctx)
    key = args.get("group_by", "category")
    counts = Counter(getattr(t, key) for t in rows)
    total = len(rows) or 1
    top = [{"key": k, "count": c, "share": round(c / total, 3)} for k, c in counts.most_common(int(args.get("top", 5)))]
    chart = {"type": "bar-horizontal", "title": f"Top {len(top)} {key}s · {label}", "x": "count", "y": "key",
             "data": top}
    return ToolResult(summary=f"{len(top)} groups over {len(rows)} rows", data={"table": top, "total": len(rows),
                                                                                "period": label, "chart": chart})


@tool("db.query")
async def db_query(args, ctx: ToolContext) -> ToolResult:
    view = args["view"]
    with db() as s:
        if view == "v_ticket_counts_by_service":
            rows = [{"service": a, "count": b} for a, b in
                    s.execute(select(Ticket.service, func.count()).group_by(Ticket.service)).all()]
        elif view == "v_open_p1":
            rows = [{"id": t.id, "title": t.title, "service": t.service} for t in s.execute(
                select(Ticket).where(Ticket.priority == "P1", Ticket.status == "open")).scalars()]
        else:  # unreachable: the schema enum is the allow-list
            raise ToolError("unknown view")
    return ToolResult(summary=f"{len(rows)} rows · read-only view", data={"rows": rows})


SCENES = {"focus": "lights 70% cool, blinds half, do-not-disturb on",
          "meeting": "lights 80% neutral, display on, mic array to conference mode",
          "presentation": "lights 30%, blinds closed, display on",
          "relax": "lights 40% warm", "off": "all off"}


@tool("home.scene")
async def home_scene(args, ctx: ToolContext) -> ToolResult:
    scene = args["scene"]
    with db() as s:
        st = s.get(HomeState, "scene") or HomeState(key="scene", value={"scene": "off"})
        prev = st.value.get("scene", "off")
        st.value = {"scene": scene}
        s.merge(st)
    return ToolResult(summary=f"{scene} mode on", data={"scene": scene, "previous": prev, "detail": SCENES[scene]},
                      compensation={"scene": prev})


@tool("files.delete")
async def files_delete(args, ctx: ToolContext) -> ToolResult:
    with db() as s:
        st = s.get(HomeState, "files")
        files = list((st.value if st else {}).get("paths", []))
        if args["path"] not in files:
            raise ToolError(f"{args['path']} not found on the team share")
        files.remove(args["path"])
        st.value = {"paths": files}
    return ToolResult(summary=f"deleted {args['path']}", data={"deleted": True},
                      episode=f"Deleted file {args['path']}")


@tool("browser.open")
async def browser_open(args, ctx: ToolContext) -> ToolResult:  # pragma: no cover - disabled by default
    raise ToolError("sandboxed browser runner is not provisioned in this deployment")
