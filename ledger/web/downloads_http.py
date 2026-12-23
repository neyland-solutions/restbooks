"""/download/<token>: the one-time links tools hand to agents over HTTP (ledger/downloads.py). Only when the
tool server is on (LEDGER_MCP_HTTP=1), since only it makes links.

No session and no cookie: the link is the key, so Claude Code can save the file with a plain download command
and the Claude app can show it as a link to click. GET spends the link; HEAD only says whether it is still good,
so a program that looks before it fetches does not use it up. An unknown, used or expired link all get the same
404, with nothing about why.
"""
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

from .. import db, downloads

ROUTE = downloads.PATH + "{token}"
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
GONE = "This download link has expired or was already used. Ask for the file again.\n"


def _take(token: str, spend: bool):
    with db.pooled() as c:
        return downloads.take(c, token) if spend else downloads.peek(c, token)


async def download(request: Request) -> Response:
    token = request.path_params.get("token", "")
    if request.method == "HEAD":
        ok = await run_in_threadpool(_take, token, False)
        return Response(status_code=200 if ok else 404, headers=NO_STORE)
    got = await run_in_threadpool(_take, token, True)
    if got is None:
        return Response(GONE, 404, NO_STORE, "text/plain")
    return Response(got["data"], 200, {**NO_STORE, "Content-Disposition": f'attachment; filename="{got["filename"]}"'},
                    got["media_type"])
