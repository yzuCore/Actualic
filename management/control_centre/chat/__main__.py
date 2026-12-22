"""Run a chat server: the global chat plus private chats by code.

    py -m management.control_centre.chat serve                    this PC only (127.0.0.1)
    py -m management.control_centre.chat serve --lan              everyone on your network
    py -m management.control_centre.chat serve --host 0.0.0.0 --port 8770 --cert c.pem --keyfile k.pem

A PC uses a server other than the global one when ACTUALIC_CHAT_SERVER is set to its address. Messages live in
memory only.
"""

import argparse
import asyncio
import socket
import ssl
import sys

from .protocol import PORT
from .server import Lobby, serve


def lan_address():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the outgoing interface
            return probe.getsockname()[0]
    except OSError:
        return "this PC's address"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="chat", description="Run a Control Centre chat server.")
    actions = parser.add_subparsers(dest="action", required=True)
    run = actions.add_parser("serve", help="Run the chat until Ctrl+C.")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--lan", action="store_true", help="Listen on every network (same as --host 0.0.0.0).")
    run.add_argument("--port", type=int, default=PORT)
    run.add_argument("--cert", help="TLS certificate, so people join with tls://")
    run.add_argument("--keyfile", help="TLS private key for --cert")
    options = parser.parse_args(argv)
    host = "0.0.0.0" if options.lan else options.host
    context = None
    if options.cert:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(options.cert, options.keyfile)
    shown = lan_address() if host == "0.0.0.0" else host
    scheme = "tls://" if context else ""

    def ready(_):
        print("The chat is open: a global chat for everyone, and private chats by code.")
        print(f"  Address  {scheme}{shown}:{options.port}")
        print(f"Point a Control Centre at it with ACTUALIC_CHAT_SERVER={scheme}{shown}:{options.port}. Ctrl+C closes it.")
        if host == "0.0.0.0":
            print("Anyone who can reach this PC can join the global chat.")

    try:
        asyncio.run(serve(Lobby(), host, options.port, ssl=context, ready=ready))
    except KeyboardInterrupt:
        print("Chat closed.")
    except OSError as error:
        print(f"Couldn't open the chat: {error.strerror or error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
