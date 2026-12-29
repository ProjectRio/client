"""Distance between two programs on this machine: passes on UDP datagrams, each a while after it came.

    python -m bullpen.lag <listen> <target> <one-way ms> [<jitter ms>]

What comes to the listen port goes on to the target port, and the answers back to whoever sent last. Jitter
adds up to that much more to each datagram, so they can arrive out of order, as on the internet. It runs
until its standard input ends, so it can't outlive the program that started it. netplay.py starts it.
"""

from __future__ import annotations

import heapq
import os
import random
import select
import socket
import sys
import threading
import time


def relay(listen: int, target: int, delay: float, jitter: float = 0) -> None:
    """Pass datagrams on for good. Times are in seconds."""
    front, back = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2))
    front.bind(("127.0.0.1", listen))
    back.bind(("127.0.0.1", 0))
    sender = None
    waiting: list[tuple[float, int, bool, bytes]] = []     # when it's due, the order it came in, which way
    count = 0
    while True:
        while waiting and waiting[0][0] <= time.perf_counter():
            _, _, onward, data = heapq.heappop(waiting)
            try:
                back.sendto(data, ("127.0.0.1", target)) if onward else front.sendto(data, sender)
            except OSError:     # nobody there: a lost datagram
                pass
        ready, _, _ = select.select([front, back], [], [],
                                    max(0.0, waiting[0][0] - time.perf_counter()) if waiting else None)
        for sock in ready:
            try:
                data, address = sock.recvfrom(65535)
            except OSError:     # Windows says here that an earlier one wasn't taken
                continue
            if sock is front:
                sender = address
            count += 1
            due = time.perf_counter() + delay + random.random() * jitter
            heapq.heappush(waiting, (due, count, sock is front, data))


def main() -> None:
    listen, target = map(int, sys.argv[1:3])
    delay, jitter = (float(ms) / 1000 for ms in (sys.argv[3:5] + ["0"])[:2])

    def stop_with_parent() -> None:
        sys.stdin.buffer.read()
        os._exit(0)
    threading.Thread(target=stop_with_parent, daemon=True).start()
    relay(listen, target, delay, jitter)


if __name__ == "__main__":
    main()
