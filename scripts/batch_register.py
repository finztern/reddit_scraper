#!/usr/bin/env python3
"""Register many accounts with a bounded number of visible browser processes."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from copy import copy
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
LOGIN = ROOT / "scripts" / "login_account.py"


def probe_exact_ip(nodes_file: str, exit_ip: str, concurrency: int) -> tuple[str, int] | None:
    """Probe alive hub SOCKS ports concurrently and return the first matching node."""
    import json

    try:
        nodes = json.loads((ROOT / nodes_file).read_text()).get("nodes", [])
    except (OSError, ValueError, AttributeError):
        return None
    alive = [node for node in nodes if node.get("alive") and node.get("port")]

    def one(node: dict) -> tuple[str, int] | None:
        port = int(node["port"])
        try:
            result = subprocess.run(
                ["curl", "-sSf", "--max-time", "8",
                 "--proxy", f"socks5h://127.0.0.1:{port}",
                 "https://api.ipify.org"],
                capture_output=True,
                text=True,
                timeout=12,
            )
            if result.returncode == 0 and result.stdout.strip() == exit_ip:
                return str(node["key"]), port
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(one, node) for node in alive]
        for future in as_completed(futures):
            match = future.result()
            if match:
                    return match
    return None


def probe_working_reddit_node(nodes_file: str, concurrency: int,
                          reddit_url: str = "https://www.reddit.com/register/") -> tuple[str, int] | None:
    """Probe alive hub nodes against Reddit and return the first usable registration node."""
    import json

    try:
        nodes = json.loads((ROOT / nodes_file).read_text()).get("nodes", [])
    except (OSError, ValueError, AttributeError):
        return None

    alive = [node for node in nodes if node.get("alive") and node.get("port")]

    def one(node: dict) -> tuple[str, int] | None:
        port = int(node["port"])
        try:
            result = subprocess.run(
                ["curl", "-sSfL", "--max-time", "12",
                 "--proxy", f"socks5h://127.0.0.1:{port}",
                 reddit_url],
                capture_output=True,
                text=True,
                timeout=16,
            )
            body = result.stdout or ""
            if result.returncode == 0 and "reddit" in body.lower():
                return str(node["key"]), port
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(one, node) for node in alive]
        for future in as_completed(futures):
            match = future.result()
            if match:
                return match
    return None


def expand_accounts(args: argparse.Namespace) -> list[str]:
    accounts = list(args.accounts)
    if args.range:
        start, end = args.range
        accounts.extend(f"{args.prefix}{n}" for n in range(start, end + 1))
    if not accounts:
        raise SystemExit("Specify account names or use --range START END")
    return list(dict.fromkeys(accounts))


def ordered_alive_nodes(nodes_file: str) -> list[tuple[str, int]]:
    """Nodes in the exact subscription order from hub/data/nodes.json."""
    try:
        nodes = json.loads((ROOT / nodes_file).read_text()).get("nodes", [])
    except (OSError, ValueError, AttributeError):
        return []
    out: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for node in nodes:
        port = node.get("port")
        if node.get("alive") and port:
            item = (str(node["key"]), int(port))
            if item not in seen:
                seen.add(item)
                out.append(item)
    return out


def build_command(account: str, args: argparse.Namespace) -> list[str]:
    if getattr(args, "manual", False):
        cmd = [sys.executable, str(LOGIN), account, "--manual-register", "--search", "--no-check"]
    else:
        cmd = [sys.executable, str(LOGIN), account, "--register", "--search", "--new-creds", "--no-check"]
    if args.direct:
        cmd.append("--direct")
    if args.headless:
        cmd.append("--headless")
    if args.timeout:
        cmd.extend(["--timeout", str(args.timeout)])
    if args.nodes_file:
        cmd.extend(["--nodes-file", args.nodes_file])
    if args.proxy:
        cmd.extend(["--proxy", args.proxy])
    if getattr(args, "exit_ip", ""):
        cmd.extend(["--exit-ip", args.exit_ip])
    if getattr(args, "node_port", 0):
        cmd.extend(["--node-port", str(args.node_port)])
    return cmd


def run_one(account: str, args: argparse.Namespace) -> tuple[str, int]:
    cmd = build_command(account, args)

    log_dir = (ROOT / args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{account}.log"
    with log_path.open("ab", buffering=0) as log:
        log.write(f"\n===== {account} =====\n".encode())
        log.write(("command: " + " ".join(cmd) + "\n").encode())
        try:
            result = subprocess.run(
                cmd,
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=args.timeout if args.timeout else None,
                check=False,
            )
            return account, result.returncode
        except subprocess.TimeoutExpired:
            log.write(b"Timed out\n")
            return account, 124


def run_manual_sequential(accounts: list[str], args: argparse.Namespace,
                          node_queue: list[tuple[str, int]]) -> tuple[int, int]:
    """Run one browser at a time; closing it always continues with the next node/account."""
    successful = skipped = 0
    for index, account in enumerate(accounts):
        account_args = copy(args)
        if node_queue:
            account_args.node_port = node_queue[index % len(node_queue)][1]
            account_args.exit_ip = ""
        _, code = run_one(account, account_args)
        if code == 0:
            successful += 1
            print(f"[ok] {account}")
        else:
            skipped += 1
            print(f"[skip/closed] {account} (exit {code}); next account starts")
    return successful, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("accounts", nargs="*", help="Account names, for example account_1 account_2")
    ap.add_argument("--range", nargs=2, type=int, metavar=("START", "END"),
                    help="Generate account_<N> names in this inclusive range")
    ap.add_argument("--prefix", default="account_", help="Prefix used with --range")
    ap.add_argument("--concurrency", type=int, default=4, help="Maximum simultaneous browser processes")
    ap.add_argument("--timeout", type=float, default=1800, help="Seconds for each registration attempt")
    ap.add_argument("--direct", action="store_true", help="Bypass VPN nodes")
    ap.add_argument("--headless", action="store_true", help="Run browsers headless (manual captcha will not be visible)")
    ap.add_argument("--nodes-file", default="hub/data/nodes.json", help="Hub nodes.json path")
    ap.add_argument("--proxy", default="", help="Optional proxy for every browser")
    ap.add_argument("--exit-ip", default="", help="Route every browser through the hub node with this exit IP")
    ap.add_argument("--node-port", type=int, default=0, help="Route every browser through this hub SOCKS port")
    ap.add_argument("--probe-ip", action="store_true",
                    help="Probe alive hub nodes for --exit-ip and print matching key/port, without starting browsers")
    ap.add_argument("--probe-concurrency", type=int, default=128,
                    help="Parallel curl probes while finding --exit-ip")
    ap.add_argument("--auto-node", action="store_true",
                    help="Probe Reddit through all alive hub nodes and use the first working node for every account")
    ap.add_argument("--manual", action="store_true",
                    help="Open one visible browser at a time for you to register manually")
    ap.add_argument("--sequential-nodes", action="store_true",
                    help="Assign one account to each alive node in subscription order")
    ap.add_argument("--log-dir", default="data/batch_register", help="Per-account log directory")
    ap.add_argument("--dry-run", action="store_true", help="Print commands without starting browsers")
    args = ap.parse_args()

    if getattr(args, "manual", False):
        args.concurrency = 1

    if args.concurrency < 1:
        ap.error("--concurrency must be at least 1")
    if args.probe_concurrency < 1:
        ap.error("--probe-concurrency must be at least 1")
    accounts = expand_accounts(args)

    sequential = getattr(args, "sequential_nodes", False) or (
        not getattr(args, "direct", False)
        and not getattr(args, "proxy", "")
        and not getattr(args, "exit_ip", "")
        and not getattr(args, "node_port", 0)
        and not getattr(args, "probe_ip", False)
    )
    node_queue = ordered_alive_nodes(args.nodes_file) if sequential else []
    if sequential and not node_queue:
        print("[batch] no alive nodes in subscription order; no browsers started")
        return 2
    if sequential:
        print(f"[batch] subscription nodes: {len(node_queue)} alive; one next account per node")

    if getattr(args, "auto_node", False):
        print(f"[batch] probing Reddit through alive hub nodes (concurrency={args.probe_concurrency})...")
        found = probe_working_reddit_node(args.nodes_file, args.probe_concurrency)
        if not found:
            print("[batch] no alive hub node returned a usable reddit.com registration page; no browsers started")
            return 2
        key, port = found
        args.node_port = port
        args.exit_ip = ""
        args.direct = False
        args.proxy = ""
        print(f"[batch] selected working node key={key} port={port}; all accounts will use this node")

    if getattr(args, "probe_ip", False):
        if not getattr(args, "exit_ip", ""):
            ap.error("--probe-ip requires --exit-ip")
        requested_ip = args.exit_ip
        found = probe_exact_ip(args.nodes_file, requested_ip, args.probe_concurrency)
        if found:
            key, port = found
            print(f"exact_exit_ip={requested_ip} key={key} port={port}")
            return 0
        print(f"no alive hub node exits through {requested_ip}")
        return 2

    if getattr(args, "exit_ip", "") and not getattr(args, "node_port", 0):
        requested_ip = args.exit_ip
        found = probe_exact_ip(args.nodes_file, requested_ip, args.probe_concurrency)
        if found:
            _, args.node_port = found
            args.exit_ip = ""
            print(f"[batch] exact exit {requested_ip} resolved to local SOCKS port {args.node_port}")
        else:
            print(f"[batch] no alive hub node exits through {args.exit_ip}; no browsers started")
            return 2

    if args.dry_run:
        for index, account in enumerate(accounts):
            account_args = copy(args)
            if node_queue:
                account_args.node_port = node_queue[index % len(node_queue)][1]
                account_args.exit_ip = ""
            print(" ".join(build_command(account, account_args)))
        return 0

    if getattr(args, "manual", False):
        successful, skipped = run_manual_sequential(accounts, args, node_queue)
        print(f"finished: {successful} registered, {skipped} closed/skipped")
        return 0

    successful = skipped = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {}
        for index, account in enumerate(accounts):
            account_args = copy(args)
            if node_queue:
                account_args.node_port = node_queue[index % len(node_queue)][1]
                account_args.exit_ip = ""
            futures[pool.submit(run_one, account, account_args)] = account
        for future in as_completed(futures):
            account = futures[future]
            try:
                _, code = future.result()
                if code == 0:
                    successful += 1
                    print(f"[ok] {account}")
                else:
                    skipped += 1
                    print(f"[skip] {account} (exit {code})")
            except Exception as exc:  # noqa: BLE001
                skipped += 1
                print(f"[skip] {account} ({type(exc).__name__})")

    print(f"finished: {successful} registered, {skipped} skipped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
