#!/usr/bin/env python3
"""Kiri: edit video by chatting with an AI. Run this, then open the link it prints."""
import argparse
import secrets
import sys
import webbrowser

from aiohttp import web

from kiri import ffx
from kiri.planner import Planner
from kiri.server import State, make_app


def main():
    a = argparse.ArgumentParser(description="Edit video by chatting with an AI.")
    a.add_argument("--port", type=int, default=8777)
    a.add_argument("--dir", default="kiri_project", help="where uploads and renders are kept")
    a.add_argument("--no-browser", action="store_true")
    args = a.parse_args()
    if not ffx.available():
        sys.exit("Kiri needs ffmpeg. Install it first (Windows: winget install ffmpeg), then open a NEW terminal and run this again.")
    token = secrets.token_urlsafe(9)
    url = f"http://127.0.0.1:{args.port}/?t={token}"
    print(f"\nKiri is running. Open:  {url}\n(only this computer can reach it)\nPress Ctrl+C to stop.\n")
    if not args.no_browser:
        webbrowser.open(url)
    web.run_app(make_app(State(args.dir, Planner()), token), host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
