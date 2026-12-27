"""A small server for AI agents (MCP). All of them talk to one engine, so they share one memory and one dictionary.

    db = qme.connect(...)
    qme.agents.serve(db)            then an agent connects to http://127.0.0.1:8765/mcp

It needs one more package:  pip install "qme-engine[agents]"
"""
from datetime import date
from decimal import Decimal

MAX_ROWS = 200          # an agent does not need more, and long answers cost it money


def serve(engine, port=8765):
    make_server(engine).run("streamable-http", host="127.0.0.1", port=port)


def make_server(engine):
    import anyio
    from mcp.server import MCPServer

    server = MCPServer("qme", log_level="WARNING", instructions=(
        "Ask questions in SQL about the company's data. Call columns(table) first: column names can be cryptic. "
        "A meaning marked as a guess may be wrong."))

    @server.tool()
    async def ask(sql: str, agent: str = "agent") -> dict:
        """Run one SELECT. agent: your name."""
        try:
            # every question gets its own thread, so a waiting one does not stop the other agents
            answer = await anyio.to_thread.run_sync(lambda: engine.ask(sql, who=f"agent {agent}"))
        except Exception as problem:
            return {"error": str(problem).strip()[:500]}
        return {"columns": answer.columns, "rows": [[plain(v) for v in row] for row in answer.rows[:MAX_ROWS]],
                "total_rows": len(answer.rows), "came_from": answer.came_from, "seconds": round(answer.seconds, 3)}

    @server.tool()
    async def tables() -> dict:
        """The tables you can ask about, and the date column of each."""
        return {info.name: info.date for info in engine.tables.values()}

    @server.tool()
    async def columns(table: str) -> list[dict]:
        """What each column of a table means."""
        lines = await anyio.to_thread.run_sync(lambda: engine.dictionary.lines(table))
        return [{"column": line["column"], "type": line["type"], "meaning": line["meaning"],
                 "guess": line["said_by"] not in (None, "database", "you"),
                 "also_written_as": line["also_written_as"]} for line in lines]

    return server


def plain(value):
    """A value that fits in JSON."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date):
        return value.isoformat()
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    return str(value)
