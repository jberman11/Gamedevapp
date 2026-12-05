#!/usr/bin/env python3
"""
Family Christmas Forum - a tiny self-hosted site for the family.

Run:   python server.py
       python server.py --no-tunnel        (local network only)
       python server.py --port 8080
       python server.py --reset-santa      (clear the Secret Santa draw, keeps names/wishes)

Data lives in one JSON file on your Desktop (christmas_forum_data.json).
It is read on start and rewritten after every save. The previous version
is kept next to it as christmas_forum_data.json.bak.

Uses only the Python standard library. If `cloudflared` is installed, a free
Cloudflare quick tunnel is started and the public https link is printed.
"""

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
SANTA_NAMES = ["moma", "dute", "phat", "g", "Val", "JUDY!!", "Emma"]
# Couples who can't draw each other (both directions). moma can be drawn by anyone.
NO_DRAW_PAIRS = [("dute", "Emma"), ("phat", "JUDY!!"), ("g", "Val")]
SECTIONS = ("food", "activities")
MAX_BODY = 64 * 1024

LOCK = threading.Lock()
DATA: dict = {}
DATA_FILE: Path


def desktop_dir() -> Path:
    home = Path.home()
    for candidate in (home / "Desktop", home / "OneDrive" / "Desktop"):
        if candidate.is_dir():
            return candidate
    return home


def empty_data() -> dict:
    return {
        "profiles": {},
        "food": [],
        "activities": [],
        "santa": {
            "names": {n: {"claimed_by": None, "wish": ""} for n in SANTA_NAMES},
            "assignments": {},
            "drawn_at": None,
        },
    }


def load_data() -> dict:
    data = empty_data()
    if DATA_FILE.exists():
        try:
            with DATA_FILE.open(encoding="utf-8") as f:
                saved = json.load(f)
            data.update({k: saved[k] for k in data if k in saved})
            # make sure every Secret Santa name exists even if the list changed
            for n in SANTA_NAMES:
                data["santa"]["names"].setdefault(n, {"claimed_by": None, "wish": ""})
            data["santa"].setdefault("assignments", {})
            data["santa"].setdefault("drawn_at", None)
            print(f"Loaded data from {DATA_FILE}")
        except (OSError, json.JSONDecodeError) as e:
            print(f"!! Could not read {DATA_FILE}: {e}")
            backup = DATA_FILE.with_suffix(f".broken-{int(time.time())}.json")
            shutil.copy2(DATA_FILE, backup)
            print(f"!! Starting empty. A copy of the unreadable file was saved to {backup}")
    else:
        print(f"No data file yet - will create {DATA_FILE} on first save")
    return data


def save_data() -> None:
    """Write atomically: temp file, keep previous as .bak, then swap in."""
    tmp = DATA_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(DATA, f, indent=2, ensure_ascii=False)
    if DATA_FILE.exists():
        shutil.copy2(DATA_FILE, DATA_FILE.with_suffix(".json.bak"))
    os.replace(tmp, DATA_FILE)


def clean(text, limit: int) -> str:
    return str(text or "").strip()[:limit]


def now() -> float:
    return time.time()


class ApiError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def need_profile(pid) -> dict:
    p = DATA["profiles"].get(str(pid or ""))
    if not p:
        raise ApiError("Make a profile first!", 403)
    return p


def public_state() -> dict:
    santa = DATA["santa"]
    return {
        "profiles": DATA["profiles"],
        "food": DATA["food"],
        "activities": DATA["activities"],
        "santa": {
            "names": santa["names"],
            "drawn": bool(santa["assignments"]),
            "drawn_at": santa["drawn_at"],
        },
    }


def find_post(section: str, post_id: str) -> dict:
    if section not in SECTIONS:
        raise ApiError("Unknown section")
    for post in DATA[section]:
        if post["id"] == post_id:
            return post
    raise ApiError("That post is gone", 404)


# ---------- actions (all called with LOCK held) ----------

def act_profile(b):
    name = clean(b.get("name"), 30)
    if not name:
        raise ApiError("Pick a name")
    pid = str(b.get("id") or "")
    profile = DATA["profiles"].get(pid)
    if not profile:
        pid = uuid.uuid4().hex[:12]
        profile = {"id": pid, "created": now()}
        DATA["profiles"][pid] = profile
    profile.update(
        name=name,
        emoji=clean(b.get("emoji"), 8) or "🎄",
        bio=clean(b.get("bio"), 300),
    )
    return {"profile": profile}


def act_post(b):
    p = need_profile(b.get("author_id"))
    section = b.get("section")
    if section not in SECTIONS:
        raise ApiError("Unknown section")
    text = clean(b.get("text"), 1000)
    if not text:
        raise ApiError("Write something first")
    kinds = {"food": ("want", "make"), "activities": ("want",)}
    kind = b.get("kind") if b.get("kind") in kinds[section] else kinds[section][0]
    post = {
        "id": uuid.uuid4().hex[:12],
        "author_id": p["id"],
        "kind": kind,
        "text": text,
        "created": now(),
        "comments": [],
        "likes": [],
    }
    DATA[section].insert(0, post)
    return {"post": post}


def act_comment(b):
    p = need_profile(b.get("author_id"))
    post = find_post(b.get("section"), b.get("post_id"))
    text = clean(b.get("text"), 500)
    if not text:
        raise ApiError("Write something first")
    post["comments"].append(
        {"id": uuid.uuid4().hex[:12], "author_id": p["id"], "text": text, "created": now()}
    )
    return {"post": post}


def act_like(b):
    p = need_profile(b.get("author_id"))
    post = find_post(b.get("section"), b.get("post_id"))
    likes = post.setdefault("likes", [])
    if p["id"] in likes:
        likes.remove(p["id"])
    else:
        likes.append(p["id"])
    return {"post": post}


def act_delete_post(b):
    p = need_profile(b.get("author_id"))
    section = b.get("section")
    post = find_post(section, b.get("post_id"))
    if post["author_id"] != p["id"]:
        raise ApiError("You can only delete your own posts", 403)
    DATA[section].remove(post)
    return {}


def act_delete_comment(b):
    p = need_profile(b.get("author_id"))
    post = find_post(b.get("section"), b.get("post_id"))
    for c in post["comments"]:
        if c["id"] == b.get("comment_id"):
            if c["author_id"] != p["id"]:
                raise ApiError("You can only delete your own comments", 403)
            post["comments"].remove(c)
            return {"post": post}
    raise ApiError("Comment not found", 404)


def santa_entry(name) -> dict:
    entry = DATA["santa"]["names"].get(name)
    if entry is None:
        raise ApiError("Unknown name")
    return entry


def act_santa_claim(b):
    p = need_profile(b.get("profile_id"))
    entry = santa_entry(b.get("name"))
    if entry["claimed_by"] and entry["claimed_by"] != p["id"]:
        raise ApiError("Someone already claimed that name")
    for e in DATA["santa"]["names"].values():
        if e["claimed_by"] == p["id"]:
            raise ApiError("You already claimed a name - unclaim it first")
    entry["claimed_by"] = p["id"]
    return {}


def act_santa_unclaim(b):
    p = need_profile(b.get("profile_id"))
    if DATA["santa"]["assignments"]:
        raise ApiError("Names are locked after the draw")
    entry = santa_entry(b.get("name"))
    if entry["claimed_by"] != p["id"]:
        raise ApiError("That isn't your name")
    entry["claimed_by"] = None
    return {}


def act_santa_wish(b):
    p = need_profile(b.get("profile_id"))
    entry = santa_entry(b.get("name"))
    if entry["claimed_by"] != p["id"]:
        raise ApiError("Claim that name first")
    entry["wish"] = clean(b.get("wish"), 600)
    return {}


def act_santa_draw(b):
    need_profile(b.get("profile_id"))
    santa = DATA["santa"]
    if santa["assignments"]:
        raise ApiError("The names have already been drawn!")
    names = list(santa["names"])
    blocked = {frozenset(p) for p in NO_DRAW_PAIRS}

    def allowed(giver, receiver):
        return giver != receiver and frozenset((giver, receiver)) not in blocked

    # shuffle until nobody draws themselves or their partner
    for _ in range(100000):
        shuffled = names[:]
        random.shuffle(shuffled)
        if all(allowed(a, b) for a, b in zip(names, shuffled)):
            break
    else:
        raise ApiError("Couldn't find a fair draw with these rules", 500)
    santa["assignments"] = dict(zip(names, shuffled))
    santa["drawn_at"] = now()
    return {}


ACTIONS = {
    "/api/profile": act_profile,
    "/api/post": act_post,
    "/api/comment": act_comment,
    "/api/like": act_like,
    "/api/delete-post": act_delete_post,
    "/api/delete-comment": act_delete_comment,
    "/api/santa/claim": act_santa_claim,
    "/api/santa/unclaim": act_santa_unclaim,
    "/api/santa/wish": act_santa_wish,
    "/api/santa/draw": act_santa_draw,
}


class Handler(BaseHTTPRequestHandler):
    server_version = "XmasForum/1.0"

    def log_message(self, fmt, *args):
        if self.command == "POST":
            sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.path}\n")

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/state":
            with LOCK:
                self.send_json(public_state())
        elif url.path == "/api/santa/mine":
            pid = parse_qs(url.query).get("profile_id", [""])[0]
            with LOCK:
                santa = DATA["santa"]
                mine = next((n for n, e in santa["names"].items() if e["claimed_by"] == pid), None)
                target = santa["assignments"].get(mine) if mine else None
                self.send_json({
                    "me": mine,
                    "target": target,
                    "wish": santa["names"][target]["wish"] if target else None,
                })
        else:
            self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        action = ACTIONS.get(urlparse(self.path).path)
        if not action:
            return self.send_json({"error": "Not found"}, 404)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self.send_json({"error": "Too long"}, 413)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.send_json({"error": "Bad request"}, 400)
        with LOCK:
            try:
                result = action(body)
            except ApiError as e:
                return self.send_json({"error": str(e)}, e.status)
            save_data()
            result["state"] = public_state()
            self.send_json(result)


def start_tunnel(port: int):
    exe = shutil.which("cloudflared")
    if not exe:
        print("\n(cloudflared not found - skipping the public link.")
        print(" Install it from https://developers.cloudflare.com/cloudflare-one/"
              "connections/connect-networks/downloads/ and run again.)\n")
        return None
    proc = subprocess.Popen(
        [exe, "tunnel", "--no-autoupdate", "--url", f"http://localhost:{port}"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )

    def watch():
        found = False
        for line in proc.stdout:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and not found:
                found = True
                url = m.group(0)
                print("\n" + "=" * 60)
                print(f"  🎄  Share this link with the family:\n\n      {url}\n")
                print("  (it changes every time you restart the server)")
                print("=" * 60 + "\n")
                try:
                    (HERE / "public_link.txt").write_text(url + "\n")
                except OSError:
                    pass

    threading.Thread(target=watch, daemon=True).start()
    return proc


def main():
    global DATA, DATA_FILE
    ap = argparse.ArgumentParser(description="Family Christmas Forum")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-tunnel", action="store_true", help="don't start cloudflared")
    ap.add_argument("--data", help="path to the JSON data file (default: Desktop)")
    ap.add_argument("--reset-santa", action="store_true",
                    help="clear the Secret Santa draw so it can be redone")
    args = ap.parse_args()

    DATA_FILE = Path(args.data).expanduser() if args.data else desktop_dir() / "christmas_forum_data.json"
    DATA = load_data()

    if args.reset_santa:
        DATA["santa"]["assignments"] = {}
        DATA["santa"]["drawn_at"] = None
        save_data()
        print("Secret Santa draw cleared.")

    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"Forum running at http://localhost:{args.port}")
    print(f"Saving to {DATA_FILE}")

    tunnel = None if args.no_tunnel else start_tunnel(args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down. Merry Christmas! 🎅")
    finally:
        server.server_close()
        if tunnel:
            tunnel.terminate()


if __name__ == "__main__":
    main()
