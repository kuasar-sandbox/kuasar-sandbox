"""Tiny deterministic guest job. The nonce lives only in the running worker."""
import argparse, csv, io, json, os, secrets, socket, time, uuid
from pathlib import Path

CSV = "region,amount\nEast,120\nEast,150\nWest,80\nWest,50\nEast,90\nEast,40\nWest,110\nWest,100\n"
MARKER = "approval-wait-fixture-v1"

def serve(root, use_files=False):
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "marker").write_text(MARKER, encoding="utf-8")
    (root / "orders.csv").write_text(CSV, encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(CSV)))
    total = {}
    nonce = secrets.token_hex(16)
    for row in rows[:4]:
        total[row["region"]] = total.get(row["region"], 0) + int(row["amount"])
    count = 4
    leave = False
    def respond(command):
        nonlocal count, leave
        if command == "finish" and count == 4:
            for row in rows[4:]:
                total[row["region"]] = total.get(row["region"], 0) + int(row["amount"])
            count = 8
            (root / "report.json").write_text(json.dumps({"count": count, "totals": total}), encoding="utf-8")
        elif command == "exit":
            leave = True
        elif command not in {"inspect", "finish"}:
            return {"error":"unknown command"}
        return {"pid": os.getpid(), "nonce": nonce, "count": count, "totals": total, "marker": (root / "marker").read_text(encoding="utf-8")}
    if use_files:
        # Local control only, no sockets or MicroVM. Stop on expiry to avoid abandoned fixtures.
        mailbox=root/"mailbox"
        mailbox.mkdir(mode=0o700)
        deadline=time.monotonic()+120
        while not leave and time.monotonic()<deadline:
            for req in mailbox.glob("*.req"):
                result=respond(req.read_text(encoding="ascii"))
                part=req.with_suffix(".tmp")
                part.write_text(json.dumps(result),encoding="utf-8")
                part.replace(req.with_suffix(".reply"))
                req.unlink()
            time.sleep(.025)
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(root / "job.sock"))
        listener.listen(4)
        while not leave:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                command = conn.makefile("rb").readline(100).strip().decode("ascii")
                conn.sendall(json.dumps(respond(command)).encode() + b"\n")

def file_request(root, command):
    box=Path(root)/"mailbox"
    req=box/(uuid.uuid4().hex+".req")
    tmp=req.with_suffix(".input")
    tmp.write_text(command,encoding="ascii")
    tmp.replace(req)
    reply=req.with_suffix(".reply")
    for _ in range(200):
        if reply.exists():
            result=reply.read_text(encoding="utf-8")
            reply.unlink()
            print(result)
            return
        time.sleep(.025)
    raise RuntimeError("Local fixture response timeout")

def request(root, command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect(str(Path(root) / "job.sock"))
        conn.sendall(command.encode("ascii") + b"\n")
        print(conn.makefile("rb").readline(4096).decode().strip())

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root")
    p.add_argument("command", choices=["serve", "inspect", "finish", "exit"])
    p.add_argument("--local-files", action="store_true")
    args = p.parse_args()
    if args.command == "serve": serve(args.root,args.local_files)
    elif args.local_files: file_request(args.root,args.command)
    else: request(args.root,args.command)
