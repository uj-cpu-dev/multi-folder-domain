"""Sender — stage 2a.

One job: prove this container can read its S3 bucket.

Nothing sends. There is no list, no form, no SMTP. The point of this
version is that the plumbing works before any of that exists.

HOW IT PROVES IT

"/" asks S3 whether the bucket is readable and returns 503 if it is not.
That is deliberate, because deploy.py already checks "/":

    docker compose exec -T caddy wget ... http://sender:3000/
    ... || echo 'sender FAILED'      ->  rollback

So a bucket we cannot read becomes a failed deploy that puts the old
release back, with no change to deploy.py at all.

WHERE THE CREDENTIALS COME FROM

Nowhere, as far as this code is concerned. boto3 reads them from the
instance role through the metadata service. There is no key in the repo,
no key in the environment, nothing to rotate.

WHY PYTHON

The standard library already has an HTTP server and, later, SMTP for the
actual sending. So the whole service needs exactly one dependency, boto3,
and that is only for S3.
"""

import html
import json
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
from botocore.exceptions import BotoCoreError, ClientError

BUCKET = os.environ.get("S3_BUCKET", "").strip()
PORT = int(os.environ.get("PORT", "3000"))


def check_bucket():
    """-> (ok, headline, detail)

    Every failure says what to do about it, because the message is the
    only thing visible when this goes wrong at 11pm.
    """
    if not BUCKET:
        return (False, "No bucket configured",
                'S3_BUCKET is empty. Add "s3BucketName" to sender/site.json '
                "and push — deploy.py passes it in from there.")
    try:
        s3 = boto3.client("s3")
        s3.head_bucket(Bucket=BUCKET)
        return (True, "Bucket readable", f"{BUCKET} answered.")
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", "?"))
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in ("404", "NoSuchBucket"):
            return (False, "No such bucket",
                    f"'{BUCKET}' does not exist. Check the name in "
                    "sender/site.json against the console.")
        if code in ("403", "AccessDenied"):
            return (False, "Not allowed to read it",
                    f"The role can reach S3 but is refused on '{BUCKET}'. "
                    "The bucket policy or the role's policy needs s3:ListBucket.")
        if code in ("301", "PermanentRedirect"):
            return (False, "Wrong region",
                    f"'{BUCKET}' lives in another region than this instance.")
        return (False, f"S3 said {code}", f"HTTP {status}. {exc}")
    except (BotoCoreError, OSError) as exc:
        # No credentials at all is nearly always the metadata hop limit:
        # a container is one hop further out than the host.
        return (False, "Could not reach S3",
                f"{type(exc).__name__}: {exc}. If this says 'credentials', the "
                "instance metadata hop limit is probably still 1 — a container "
                "cannot read the instance role at 1.")


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>Sender</title>
<style>
:root{{--bg:#fbfbfa;--card:#fff;--ink:#1a1a18;--soft:#6b6b66;--line:#e6e6e2;
--good:#1f6f5c;--bad:#a33a2a}}
@media(prefers-color-scheme:dark){{:root{{--bg:#141413;--card:#1c1c1a;
--ink:#f0efea;--soft:#9a9a93;--line:#2e2e2a;--good:#4ba88c;--bad:#e08370}}}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;background:var(--bg);color:var(--ink);
font:16px/1.6 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif;
display:grid;place-items:center;padding:24px}}
main{{width:100%;max-width:560px;background:var(--card);
border:1px solid var(--line);border-radius:16px;padding:32px}}
.dot{{display:inline-block;width:9px;height:9px;border-radius:50%;
margin-right:9px;vertical-align:middle;background:var(--{tone})}}
h1{{margin:0 0 4px;font-size:22px;letter-spacing:-.01em}}
p{{margin:0 0 14px;color:var(--soft)}}
p.lead{{color:var(--ink)}}
code{{background:color-mix(in srgb,var(--ink) 8%,transparent);
padding:1px 5px;border-radius:4px;font-size:.9em}}
ol{{margin:0;padding-left:20px;color:var(--soft)}}
ol li{{margin:6px 0}} ol li.done{{color:var(--good)}}
.meta{{margin-top:28px;padding-top:16px;border-top:1px solid var(--line);
font-size:13px;color:var(--soft);display:flex;justify-content:space-between;
gap:12px;flex-wrap:wrap}}
</style></head><body><main>
<h1><span class="dot"></span>{headline}</h1>
<p class="lead">{detail}</p>
<p>Nothing sends from here. This version exists only to prove the container
can read its bucket — and to fail the deploy if it cannot.</p>
<ol>
<li class="done">Domain serving a page</li>
<li{step2}>Reads its bucket</li>
<li>Upload a list, see it on screen</li>
<li>Send ten, to myself only</li>
<li>Fifty a day for a week</li>
<li>Grow to a thousand</li>
</ol>
<div class="meta"><span>bucket: <code>{bucket}</code></span>
<span>{hostname}</span></div>
</main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "sender"

    def log_message(self, fmt, *args):
        # One line per request, no client address, so the container log is
        # readable with `docker compose logs sender`.
        print(f"{fmt % args}", flush=True)

    def _send(self, status, body, ctype="text/html; charset=utf-8"):
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        ok, headline, detail = check_bucket()

        if path == "/health":
            # For anything that wants a machine answer rather than a page.
            self._send(200 if ok else 503,
                       json.dumps({"ok": ok, "bucket": BUCKET,
                                   "headline": headline, "detail": detail}),
                       "application/json")
            return

        if path != "/":
            self._send(404, "<p>not here</p>")
            return

        self._send(200 if ok else 503, PAGE.format(
            tone="good" if ok else "bad",
            headline=html.escape(headline),
            detail=html.escape(detail),
            step2=' class="done"' if ok else "",
            bucket=html.escape(BUCKET or "(not set)"),
            hostname=html.escape(socket.gethostname()),
        ))


if __name__ == "__main__":
    print(f"sender listening on {PORT}, bucket={BUCKET or '(not set)'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
