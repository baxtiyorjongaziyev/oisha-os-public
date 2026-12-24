#!/usr/bin/python3 -I
"""Run inside the bot service. The server determines role and allowed operations."""
import json
import socket
import sys

with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(20)
    client.connect("/run/oisha-roles/bridge.sock")
    client.sendall(json.dumps(sys.argv[1:]).encode() + b"\n")
    data = json.loads(client.makefile("rb").readline(1048576))
    print(json.dumps(data, ensure_ascii=False))
    sys.exit(0 if data.get("status") == 200 else 1)
