"""本地多账号邮件工作台（修订版）。

纯标准库实现：
- 静态托管前端（site/）与样本数据（data/）；
- 按 lab.json 注入网络延迟，复现旧正文晚到的竞态场景；
- 摘要 / 正文 / 附件分离：未读清单只取摘要，正文按需打开；
- 已读状态只在“打开正文”时于服务端落账，摘要、切箱、发送回执均不改动；
- 单回只投原发件人；回全按公开地址投递并排除当前发件账号；密送箱永不收回复；
- 各收件箱副本独立持久化（records/state.json）。
"""

import argparse
import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SITE_DIR = PROJECT_ROOT / "site"
MAIL_DIR = DATA_DIR / "mail"
STATE_PATH = PROJECT_ROOT / "records" / "state.json"


class Store:
    """线程安全的已读 / 副本持久化存储。"""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.state = {
            "read": {"A": [], "B": []},
            "copies": {"A": [], "B": [], "from": [], "bcc": []},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                for box in ("A", "B"):
                    self.state["read"][box] = list(saved.get("read", {}).get(box, []))
                for box in ("A", "B", "from", "bcc"):
                    self.state["copies"][box] = list(saved.get("copies", {}).get(box, []))
            except (ValueError, OSError):
                pass

    def _flush(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def is_read(self, box, mail_id):
        with self.lock:
            return mail_id in self.state["read"].get(box, [])

    def mark_read(self, box, mail_id):
        with self.lock:
            bucket = self.state["read"].setdefault(box, [])
            if mail_id not in bucket:
                bucket.append(mail_id)
                self._flush()
            return list(bucket)

    def add_copy(self, box, entry):
        with self.lock:
            self.state["copies"].setdefault(box, []).append(entry)
            self._flush()

    def copies(self, box):
        with self.lock:
            return list(self.state["copies"].get(box, []))

    def reset(self):
        with self.lock:
            self.state = {
                "read": {"A": [], "B": []},
                "copies": {"A": [], "B": [], "from": [], "bcc": []},
            }
            self._flush()


def build_app(manifest: dict, store: Store):
    accounts = manifest["accounts"]
    origin = manifest["origin"]
    mailboxes = manifest["mailboxes"]
    delays = manifest.get("delay_ms", {})

    def public(person):
        a = accounts[person]
        return {"id": person, "name": a["name"], "address": a["address"]}

    def locate(box, n):
        if box not in mailboxes:
            return None
        for item in mailboxes[box]:
            if item["n"] == n:
                return item
        return None

    def send_envelope(box, mail_id, mode, text):
        """按规则构造回复信封。密送地址在任何分支都不会出现。"""
        customer = public(origin["from"])
        sender = public(box)
        subject = "Re: " + origin["subject"]
        base = {
            "id": f"{mode == 'all' and '回全' or '单回'}-{mail_id}-{time.time_ns()}",
            "kind": mode,
            "inReplyTo": mail_id,
            "subject": subject,
            "text": text or "",
            "from": sender,
            "ts": time.time(),
        }
        if mode == "single":
            # 单回：只投原发件人。
            return {**base, "to": [customer], "cc": []}
        # 回全：公开收件人（客服甲、乙）去掉当前发件账号，原发件人保留。
        others = [public(p) for p in origin["to"] if p != box]
        return {**base, "to": [customer], "cc": others}

    class Handler(BaseHTTPRequestHandler):
        server_version = "LocalMailLab/2.0"

        def log_message(self, fmt, *args):
            pass

        def _json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _not_found(self):
            self._json({"error": "not found"}, 404)

        @staticmethod
        def _split_box_n(path):
            # 解析 /api/<资源>/<box>/<n>，非法编号返回 None 由调用方回 404。
            parts = path.strip("/").split("/")
            if len(parts) != 4:
                return None
            try:
                return parts[2], int(parts[3])
            except ValueError:
                return None

        def _read_json_body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError:
                return {}

        def _maybe_delay(self):
            delay = delays.get(urlparse(self.path).path, 0)
            if delay:
                time.sleep(delay / 1000)

        # ---- 路由 ----
        def do_GET(self):
            self._maybe_delay()
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/accounts":
                    return self._json({
                        "accounts": accounts,
                        "origin": {
                            "id": origin["id"],
                            "subject": origin["subject"],
                            "from": public(origin["from"]),
                            "to": [public(p) for p in origin["to"]],
                        },
                    })
                if path.startswith("/api/inbox/"):
                    return self._inbox(path.rsplit("/", 1)[-1])
                if path.startswith("/api/mail/"):
                    return self._mail_body(path)
                if path.startswith("/api/attachment/"):
                    return self._attachment(path)
                if path.startswith("/api/copies/"):
                    return self._copies(path.rsplit("/", 1)[-1])
                return self._static(path)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/send":
                    return self._send(self._read_json_body())
                if path.startswith("/api/read/"):
                    return self._mark_read(path)
                if path == "/api/reset":
                    store.reset()
                    return self._json({"ok": True})
                self._not_found()
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                return

        # ---- API 处理 ----
        def _inbox(self, box):
            if box in ("from", "bcc"):
                return self._copies(box)
            if box not in mailboxes:
                return self._not_found()
            items = []
            for item in mailboxes[box]:
                doc = json.loads((MAIL_DIR / item["file"]).read_text(encoding="utf-8"))
                items.append({
                    "n": item["n"],
                    "id": item["id"],
                    "subject": doc["subject"],
                    "unread": not store.is_read(box, item["id"]),
                    "hasAttachment": True,
                })
            # 本箱收到的回复副本与原信并列、各自独立，不参与已读统计。
            self._json({
                "box": box,
                "account": public(box),
                "items": items,
                "copies": store.copies(box),
            })

        def _mail_body(self, path):
            parsed = self._split_box_n(path)
            # /api/mail/<box>/<n>
            if not parsed:
                return self._not_found()
            box, n = parsed
            item = locate(box, n)
            if not item:
                return self._not_found()
            doc = json.loads((MAIL_DIR / item["file"]).read_text(encoding="utf-8"))
            # 纯读取：不在此处落已读。客户端只有在正文真正渲染（打开）后，
            # 才另行调用 POST /api/read；被中止的迟到响应不会改变任何状态。
            self._json({
                "box": box,
                "n": item["n"],
                "id": doc["id"],
                "subject": doc["subject"],
                "body": doc["body"],
                "proof": doc["proof"],
                "attachmentName": item["attachment"],
                "envelope": {
                    "from": public(origin["from"]),
                    "to": [public(p) for p in origin["to"]],
                    "viewer": public(box),
                },
                "read": store.is_read(box, item["id"]),
            })

        def _mark_read(self, path):
            parsed = self._split_box_n(path)
            # /api/read/<box>/<n>
            if not parsed:
                return self._not_found()
            box, n = parsed
            item = locate(box, n)
            if not item:
                return self._not_found()
            read_set = store.mark_read(box, item["id"])
            self._json({"box": box, "id": item["id"], "read": read_set})

        def _attachment(self, path):
            parsed = self._split_box_n(path)
            if not parsed:
                return self._not_found()
            box, n = parsed
            item = locate(box, n)
            if not item:
                return self._not_found()
            data = (MAIL_DIR / item["attachment"]).read_bytes()
            self.send_response(200)
            ctype = mimetypes.guess_type(item["attachment"])[0] or "application/octet-stream"
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{item["attachment"]}"',
            )
            self.end_headers()
            self.wfile.write(data)

        def _copies(self, box):
            if box == "bcc":
                # 密送箱只持有原信副本；回复信封从不包含密送地址。
                entry = {
                    "kind": "original",
                    "id": origin["id"],
                    "subject": origin["subject"],
                    "from": public(origin["from"]),
                    "to": [public(p) for p in origin["to"]],
                    "receivedAsBcc": public("bcc"),
                }
                return self._json({"box": "bcc", "account": public("bcc"), "items": [entry]})
            if box != "from":
                return self._not_found()
            return self._json({"box": "from", "account": public("from"), "items": store.copies("from")})

        def _send(self, payload):
            box = payload.get("box")
            mail_id = payload.get("id")
            mode = payload.get("mode")
            if box not in ("A", "B") or mode not in ("single", "all"):
                return self._json({"error": "bad request"}, 400)
            try:
                n = int(payload.get("n", 0))
            except (TypeError, ValueError):
                return self._json({"error": "bad request"}, 400)
            if not locate(box, n):
                return self._json({"error": "unknown mail"}, 404)
            envelope = send_envelope(box, mail_id, mode, payload.get("text", ""))
            # 受理：原发件人（客户箱）必得副本；回全另投另一公开客服箱的同级副本。
            store.add_copy("from", envelope)
            if mode == "all":
                other = next((p for p in origin["to"] if p != box), None)
                if other:
                    store.add_copy(other, {**envelope, "receivedAs": "cc"})
            # 密送箱不在任何信封内，两种回复都不会落进密送箱。
            # 发送回执不改变任何已读状态。
            self._json({"accepted": True, "receipt": envelope})

        # ---- 静态文件 ----
        def _static(self, path):
            if path == "/":
                path = "/index.html"
            target = (SITE_DIR / path.lstrip("/")).resolve()
            if not str(target).startswith(str(SITE_DIR.resolve())) or not target.is_file():
                return self._not_found()
            data = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or target.suffix in (".js", ".mjs"):
                ctype = "text/html; charset=utf-8" if target.suffix == ".html" else "application/javascript; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    return Handler


def serve(host, port, manifest, store):
    handler = build_app(manifest, store)
    with ThreadingHTTPServer((host, port), handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://{host}:{httpd.server_port}"
        finally:
            httpd.shutdown()
            thread.join()


def main():
    global MAIL_DIR, DATA_DIR
    parser = argparse.ArgumentParser(description="本地多账号邮件工作台（修订版）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--data", default=str(DATA_DIR))
    parser.add_argument("--state", default=str(STATE_PATH))
    args = parser.parse_args()

    DATA_DIR = Path(args.data)
    MAIL_DIR = DATA_DIR / "mail"
    manifest = json.loads((DATA_DIR / "lab.json").read_text(encoding="utf-8"))
    store = Store(Path(args.state))

    for url in serve(args.host, args.port, manifest, store):
        print(url, flush=True)
        threading.Event().wait()


if __name__ == "__main__":
    main()
