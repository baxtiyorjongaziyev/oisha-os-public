"""Local bot handoffs. Linux peer identity only; never accept roles or URLs from callers."""
import http.client
import json
import os
import re
import socket
import socketserver
import subprocess
import struct
from pathlib import Path

SOCKET = "/run/oisha-roles/bridge.sock"
SERVICES = {
    "/system.slice/oisha.service": ("deploy", "oisha"),
    "/system.slice/openclaw-gateway.service": ("mrjon", "mrjon"),
    "/system.slice/hermes-gateway.service": ("hermes", "amina"),
}
DOMAINS = {
    "oisha": ("crm", "sales", "finance", "calls", "operations"),
    "amina": ("hr", "training", "knowledge", "onboarding"),
    "mrjon": ("strategy", "research", "calendar", "brief"),
}


def identity(sock):
    import pwd

    pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    group = Path(f"/proc/{pid}/cgroup").read_text().strip().removeprefix("0::")
    account, role = SERVICES[group]
    if uid != pwd.getpwnam(account).pw_uid:
        raise PermissionError
    return role


def route(role, args):
    op, *rest = args
    if op == "lessons" and not rest:
        return "/api/lessons", None
    if op == "reviews" and not rest:
        return "/api/tasks?status=done&limit=50", None
    if op == "inbox" and len(rest) <= 1:
        page = int(rest[0]) if rest else 1
        if not 1 <= page <= 1000000:
            raise ValueError
        return f"/api/tasks?owner={role}&status=active&limit=50&offset={(page - 1) * 50}", None
    if op == "negotiate":
        domain, key, days, title = rest
        if not re.fullmatch(r"[1-9]|[12][0-9]|30", days):
            raise ValueError
        path, data = route(role, ["handoff", domain, key, title])
        if data["owner"] == role:
            raise ValueError
        return path, dict(data, payload={"protocol": "internal-window-v1", "days": int(days)})
    if op == "handoff":
        domain, key, title = rest
        owner = next(k for k, domains in DOMAINS.items() if domain in domains)
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", key) or not 1 <= len(title.strip()) <= 300:
            raise ValueError
        return "/api/tasks", dict(owner=owner, domain=domain, title=title.strip(),
                                  idempotency_key=f"{role}:{domain}:{key}")
    if op in ("status", "claim", "complete", "fail"):
        task = rest[0]
        if not re.fullmatch(r"[a-f0-9]{32}", task):
            raise ValueError
        path = "/api/tasks/" + task
        if op == "status" and len(rest) == 1:
            return path, None
        if op == "claim" and len(rest) == 1:
            return path + "/claim", {}
        if len(rest) == 2 and 1 <= len(rest[1].strip()) <= 400:
            if op == "complete":
                return path + "/complete", {"evidence": {"reference": rest[1]}}
            if op == "fail":
                return path + "/fail", {"error": rest[1]}
    raise ValueError


def request(role, args, tokens):
    path, data = route(role, args)
    if args[0] == "handoff" and data["owner"] != role and os.getenv("OISHA_INTERNAL_NEGOTIATION") == "1":
        data["payload"] = {"protocol": "internal-window-v1", "days": 1}
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=12)
    try:
        headers = {"Authorization": "Bearer " + tokens[role], "Content-Type": "application/json"}
        connection.request("GET" if data is None else "POST", path,
                     None if data is None else json.dumps(data), headers)
        response = connection.getresponse()
        if response.status != 200:
            return {"status": response.status}
        result = json.loads(response.read(524288))
        if args[0] == "reviews":
            result = [t for t in result if t["created_by"] == "oisha" and role in (t["owner"], "oisha")
                      and isinstance(t.get("evidence"), dict) and t["evidence"].get("worker") == "sales_review_v1"]
        if args[0] == "inbox":
            result = [t for t in result if t["owner"] == role]
        if args[0] == "status" and role not in (result["owner"], result["created_by"]):
            return {"status": 404}
        return {"status": 200, "result": result}
    finally:
        connection.close()


class Handler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        try:
            role = identity(self.request)
            args = json.loads(self.rfile.readline(4096))
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                raise ValueError
            if args[0] not in ("lessons", "inbox", "status", "reviews") and not self.server.writes:
                answer = {"status": 403}
            else:
                answer = request(role, args, self.server.tokens)
            print(role, answer["status"], flush=True)
        except (OSError, KeyError, ValueError, TypeError, IndexError, StopIteration,
                http.client.HTTPException, RecursionError):
            answer = {"status": 403}
        self.wfile.write(json.dumps(answer).encode() + b"\n")


if __name__ == "__main__":
    path = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "roles"
    tokens = json.loads(path.read_text())
    if set(tokens) != set(DOMAINS) or len(set(tokens.values())) != 3 or not all(tokens.values()):
        raise SystemExit("Invalid role configuration")
    Path(SOCKET).unlink(missing_ok=True)
    with socketserver.UnixStreamServer(SOCKET, Handler) as server:
        for account in ("hermes", "mrjon"):
            subprocess.run(["/usr/bin/setfacl", "-m", f"u:{account}:--x", "/run/oisha-roles"], check=True)
            subprocess.run(["/usr/bin/setfacl", "-m", f"u:{account}:rw-", SOCKET], check=True)
        server.tokens = tokens
        server.writes = os.getenv("OISHA_ROLE_HANDOFF") == "1"
        server.serve_forever()
