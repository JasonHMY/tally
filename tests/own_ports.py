"""Ports for one test alone: the system picks them, so that no two tests that run at the same time, nor an installed Tally,
are in each other's way."""

import socket


def own_ports(count=1):
    found = [socket.socket() for _ in range(count)]
    try:
        for one in found:
            one.bind(("127.0.0.1", 0))
        return [one.getsockname()[1] for one in found]
    finally:
        for one in found:
            one.close()
