#!/usr/bin/env python3

# consul-client-tail: a read-only liveness tail of the local access path on each
# Consul client named in an inventory, for use during a rolling server upgrade.
# It answers the one question the servers cannot: does each client still serve
# its apps? Per client it reads the KV keys, services, and DNS names declared for
# that client (the same paths a consumer uses), plus the agent's own checks.
#
# Node failure and a service's healthy count are already visible from the servers
# (consul-server-tail, consul-state-verify); this tool covers only the residual
# that is irreducibly client-local. What is displayed: README.md.
#
# Maintainer notes: every target is declared statically per client in the
# inventory; the inventory is the only input that defines what to probe. The tool
# tails, printing a client's line only when its set of failing probes changes, so
# a clean window stays quiet. Standard library only. Plain dialect (no
# comprehensions, no ternaries, no lambda; nesting kept to for -> if).

import argparse
import json
import socket
import struct
import sys
import time
import urllib.error
import urllib.request


def now():
    return time.strftime("%H:%M:%S")


def err_text(e):
    # URLError carries .reason; a bare OSError/TimeoutError does not.
    reason = getattr(e, "reason", None)
    if reason is not None:
        return str(reason)
    return str(e)


def get_json(http, path, timeout):
    with urllib.request.urlopen("http://" + http + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# --- probes: each returns (ok, detail) ---


def probe_kv(http, key, timeout):
    try:
        entries = get_json(http, "/v1/kv/" + key, timeout)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, "kv " + key + ": missing (404)"
        return False, "kv " + key + ": HTTP " + str(e.code)
    except (urllib.error.URLError, OSError) as e:
        return False, "kv " + key + ": " + err_text(e)
    if not entries:
        return False, "kv " + key + ": empty"
    return True, "kv " + key + ": ok"


def probe_service(http, name, timeout):
    try:
        instances = get_json(http, "/v1/health/service/" + name + "?passing", timeout)
    except urllib.error.HTTPError as e:
        return False, "service " + name + ": HTTP " + str(e.code)
    except (urllib.error.URLError, OSError) as e:
        return False, "service " + name + ": " + err_text(e)
    if not instances:
        return False, "service " + name + ": 0 passing"
    return True, "service " + name + ": " + str(len(instances)) + " passing"


def probe_checks(http, timeout):
    try:
        checks = get_json(http, "/v1/agent/checks", timeout)
    except urllib.error.HTTPError as e:
        return False, "agent/checks: HTTP " + str(e.code)
    except (urllib.error.URLError, OSError) as e:
        return False, "agent/checks: " + err_text(e)
    bad = []
    for check_id in checks:
        status = checks[check_id].get("Status", "")
        if status != "passing":
            bad.append(check_id + "=" + status)
    if bad:
        return False, "agent/checks: " + ",".join(bad)
    return True, "agent/checks ok"


def encode_qname(name):
    # DNS name to wire labels: each label prefixed by its length, terminated 0.
    out = b""
    for label in name.split("."):
        out += bytes([len(label)]) + label.encode("ascii")
    out += b"\x00"
    return out


def probe_dns(dns_addr, name, timeout):
    # Minimal DNS A query over UDP to the agent's DNS port. We only need the
    # answer count: >= 1 means the name still resolves through this client.
    host, _, port = dns_addr.rpartition(":")
    header = struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    question = encode_qname(name) + struct.pack(">HH", 1, 1)  # QTYPE=A, QCLASS=IN
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(header + question, (host, int(port)))
        data, _ = sock.recvfrom(4096)
    except (OSError, socket.timeout) as e:
        return False, "dns " + name + ": " + str(e)
    finally:
        sock.close()
    if len(data) < 12:
        return False, "dns " + name + ": short response"
    ancount = struct.unpack(">H", data[6:8])[0]
    if ancount < 1:
        return False, "dns " + name + ": 0 answers"
    return True, "dns " + name + ": " + str(ancount) + " answer(s)"


def probe_client(client, timeout):
    # client["http"]/["dns"] say where to reach the agent; client["probe"] holds
    # what to read there. Returns the sorted list of failing details (an empty
    # list means all probes passed).
    http = client["http"]
    probe = client.get("probe", {})
    failing = []
    for key in probe.get("kv", []):
        ok, detail = probe_kv(http, key, timeout)
        if not ok:
            failing.append(detail)
    for name in probe.get("services", []):
        ok, detail = probe_service(http, name, timeout)
        if not ok:
            failing.append(detail)
    dns_addr = client.get("dns", "")
    for name in probe.get("dns", []):
        if dns_addr == "":
            failing.append("dns " + name + ": no dns address for this client")
            continue
        ok, detail = probe_dns(dns_addr, name, timeout)
        if not ok:
            failing.append(detail)
    ok, detail = probe_checks(http, timeout)
    if not ok:
        failing.append(detail)
    failing.sort()
    return failing


def load_clients(path):
    with open(path) as f:
        inv = json.load(f)
    clients = inv.get("clients", [])
    if len(clients) == 0:
        raise ValueError(path + ': "clients" must list at least one client')
    for client in clients:
        if client.get("http", "") == "":
            raise ValueError(path + ': each client needs a non-empty "http" address')
    return clients


def report(http, failing):
    if len(failing) == 0:
        print(now() + "  OK    " + http)
        return
    print(now() + "  FAIL  " + http)
    for detail in failing:
        print("    " + detail)


def run_tail(clients, interval, timeout):
    # Print a client's line only when its set of failing probes changes.
    last = {}
    print(
        now()
        + "  consul-client-tail  "
        + str(len(clients))
        + " client(s), every "
        + str(interval)
        + "s"
    )
    for client in clients:
        failing = probe_client(client, timeout)
        report(client["http"], failing)
        last[client["http"]] = tuple(failing)
    sys.stdout.flush()
    while True:
        time.sleep(interval)
        for client in clients:
            failing = probe_client(client, timeout)
            sig = tuple(failing)
            if last.get(client["http"]) != sig:
                report(client["http"], failing)
                last[client["http"]] = sig
        sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser(
        prog="consul-client-tail",
        description="liveness tail of each Consul client's local access path, declared in an inventory",
    )
    ap.add_argument(
        "--inventory",
        required=True,
        help="inventory.json: the clients and their kv/service/dns targets",
    )
    ap.add_argument(
        "--interval", type=int, default=5, help="polling interval in seconds"
    )
    ap.add_argument(
        "--timeout", type=float, default=2.0, help="per-request timeout in seconds"
    )
    args = ap.parse_args()

    try:
        clients = load_clients(args.inventory)
    except (OSError, ValueError, json.JSONDecodeError) as e:
        print("consul-client-tail: " + str(e), file=sys.stderr)
        sys.exit(64)

    try:
        run_tail(clients, args.interval, args.timeout)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
