#!/usr/bin/python3
"""Collector for the box's logs, on a machine of the LAN that stays up.

The box freezes without a word and only a power cycle brings it back: what it logged to its own
disk stops a second or two before, and its RAM (pstore) does not survive the power cut. So it
sends everything here as it goes:

  UDP 5514  its syslog (syslogd -R: the kernel log through klogd, every service)
  TCP 5515  flight-rec's beat, one line a second (interrupt counts per CPU, disk queue, memory)

One file a day of each in ~/Library/Logs/airties, every line stamped with this machine's clock.
When the beats stop, events.log says when, then what still answers from outside every 5 s (ping:
the kernel's network stack; ports 22 and 3033: userspace), until they come back.

Run by launchd (tools/se.synthe.airties-logs.plist). No dependency, Python 3.9.
"""
import datetime
import ipaddress
import os
import selectors
import socket
import subprocess
import sys
import time

DIR = os.path.expanduser(os.environ.get("AIRTIES_LOG_DIR", "~/Library/Logs/airties"))
SYSLOG_PORT = 5514
BEAT_PORT = 5515
KEEP_DAYS = 14          # the beats are ~30 MB a day: 400 MB at most
SILENCE = 5             # seconds without a beat before the probes start
PROBE_EVERY = 5
PROBE_PORTS = (22, 3033)


def stamp():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def write(kind, text):
    """Append to today's file of that kind; opened each time, so a deleted file comes back."""
    path = os.path.join(DIR, f"{kind}-{datetime.date.today().isoformat()}.log")
    with open(path, "a", encoding="utf-8", errors="replace") as f:
        f.write(f"{stamp()} {text}\n")


def event(text):
    with open(os.path.join(DIR, "events.log"), "a", encoding="utf-8") as f:
        f.write(f"{stamp()} {text}\n")


def prune():
    limit = time.time() - KEEP_DAYS * 86400
    for name in os.listdir(DIR):
        path = os.path.join(DIR, name)
        if name.startswith(("syslog-", "beat-")) and os.path.getmtime(path) < limit:
            os.remove(path)


def local(addr):
    ip = ipaddress.ip_address(addr)
    return ip.is_private or ip.is_link_local or ip.is_loopback


def probe(host):
    """What answers from outside: 'ping=ok 22=ok 3033=no'."""
    ping = subprocess.run(["/sbin/ping", "-c", "1", "-t", "1", host],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    out = ["ping=" + ("ok" if ping else "no")]
    for port in PROBE_PORTS:
        try:
            socket.create_connection((host, port), timeout=1).close()
            out.append(f"{port}=ok")
        except OSError:
            out.append(f"{port}=no")
    return " ".join(out)


def main():
    os.makedirs(DIR, exist_ok=True)
    sel = selectors.DefaultSelector()

    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp.bind(("0.0.0.0", SYSLOG_PORT))
    sel.register(udp, selectors.EVENT_READ, "udp")

    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp.bind(("0.0.0.0", BEAT_PORT))
    tcp.listen(4)
    sel.register(tcp, selectors.EVENT_READ, "tcp")

    buffers = {}            # beat connection -> bytes not yet ended by a newline
    box = None              # the address the beats come from
    last_beat = 0.0         # monotonic
    last_line = ""
    silent = False
    last_probe = 0.0
    last_probe_text = ""
    last_prune = 0.0
    event(f"collector started (udp {SYSLOG_PORT}, tcp {BEAT_PORT})")

    while True:
        for key, _ in sel.select(timeout=1):
            if key.data == "udp":
                data, (addr, _port) = udp.recvfrom(65535)
                if local(addr):
                    for line in data.decode("utf-8", "replace").splitlines():
                        write("syslog", f"{addr} {line}")
            elif key.data == "tcp":
                conn, (addr, _port) = tcp.accept()
                if not local(addr):
                    conn.close()
                    continue
                conn.setblocking(False)
                buffers[conn] = b""
                sel.register(conn, selectors.EVENT_READ, addr)
                event(f"beats: {addr} connected")
            else:
                conn, addr = key.fileobj, key.data
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    event(f"beats: {addr} closed the connection")
                    sel.unregister(conn)
                    conn.close()
                    del buffers[conn]
                    continue
                *lines, buffers[conn] = (buffers[conn] + data).split(b"\n")
                for raw in lines:
                    last_line = raw.decode("utf-8", "replace")
                    write("beat", last_line)
                box, last_beat = addr, time.monotonic()
                if silent:
                    silent = False
                    event(f"beats back: {last_line}")

        now = time.monotonic()
        if box and not silent and now - last_beat > SILENCE:
            silent, last_probe, last_probe_text = True, 0.0, ""
            event(f"BEATS STOPPED, the last one {now - last_beat:.0f} s ago: {last_line}")
        if silent and now - last_probe >= PROBE_EVERY:
            last_probe = now
            text = probe(box)
            if text != last_probe_text:     # only the changes: a freeze can last hours
                last_probe_text = text
                event(f"probe {box}: {text}")
        if now - last_prune > 3600:
            last_prune = now
            prune()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
