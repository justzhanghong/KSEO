"""Render a candidate Nginx HTTP configuration from a frozen full baseline."""

import argparse
from ipaddress import IPv4Address
from pathlib import Path
import re


POOL = "kseo_xtml_recovery"


def endpoint(value):
    host, port = value.split(":")
    number = int(port)
    if not 1024 <= number <= 65535:
        raise ValueError("Expected a private IPv4 address and a valid admission port")
    return f"{IPv4Address(host)}:{number}"


def render(original, active, candidate, percent):
    active, candidate = endpoint(active), endpoint(candidate)
    if active == candidate or percent not in (0, 10, 50, 100):
        raise ValueError("Choose a distinct candidate and a 0/10/50/100 rollout stage")
    if re.search(r"(?m)^\s*worker_shutdown_timeout\s", original):
        raise ValueError("Remove the worker shutdown deadline before attempting a no-interruption reload")
    proxy = re.compile(rf"(?m)^(?P<indent>[ \t]+)proxy_pass http://{re.escape(active)};[ \t]*$")
    matches = list(proxy.finditer(original))
    if len(matches) != 1 or POOL in original or original.count("http {\n") != 1:
        raise ValueError("Expected one active admission route in the full frozen Nginx configuration")
    if percent == 0:
        return original
    if percent == 100:
        return proxy.sub(lambda match: f"{match['indent']}proxy_pass http://{candidate};", original)
    match, = matches
    # Keep any existing failover policy in the coding location. Do not add
    # a duplicate directive or enable retries for inference POSTs.
    location = original.rfind("location / {", 0, match.start())
    if location == -1 or "}" in original[location:match.start()]:
        raise ValueError("The admission route must be in the coding root location")
    location_end = original.find("}", match.end())
    if location_end == -1:
        raise ValueError("The coding location is incomplete")
    retries = re.findall(r"(?m)^\s*proxy_next_upstream\s+([^;]+);", original[location:location_end])
    if retries and retries != ["off"]:
        raise ValueError("Review the coding location's existing upstream retry policy")
    indent = match["indent"]
    route = f"{indent}proxy_pass http://{POOL};"
    if not retries:
        route += f"\n{indent}proxy_next_upstream off;"
    config = original[:match.start()] + route + original[match.end():]
    pool = (f"    upstream {POOL} {{\n"
            f"        server {active} weight={100 - percent} max_fails=0;\n"
            f"        server {candidate} weight={percent} max_fails=0;\n"
            "    }\n")
    return config.replace("http {\n", "http {\n" + pool, 1)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--baseline", type=Path, required=True)
    cli.add_argument("--active", required=True)
    cli.add_argument("--candidate", required=True)
    cli.add_argument("--percent", type=int, choices=(0, 10, 50, 100), required=True)
    args = cli.parse_args()
    print(render(args.baseline.read_text(), args.active, args.candidate, args.percent), end="")


if __name__ == "__main__":
    main()
