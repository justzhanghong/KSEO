#!/usr/bin/env python3
"""Inspect and transactionally withdraw exact, already-drained Dynamo workers."""
import argparse
from base64 import b64decode, b64encode
from datetime import datetime
import json
import os
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, Request

from runtime import ADDR, ETCD, KEEP as KEPT, PROD as NAMESPACE, RETIRE as RETIRED, ROOT, ROLES, START

BASE = ETCD
HOST_ROLES = {str(node): ("backend" if role == "decode" else role) for node, role in ROLES.items()}
NODES_BY_IP = {address: str(node) for node, address in ADDR.items()}
KEEP = set(map(str, KEPT))
RETIRE = set(map(str, RETIRED))
HTTP = build_opener(ProxyHandler({}))


def encoded(s):
    return b64encode(s.encode()).decode()


def unpack(s):
    return json.loads(b64decode(s))


def rpc(action, payload):
    req = Request(BASE + "/v3/" + action, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with HTTP.open(req, timeout=7) as result:
        return json.load(result)


def namespace_rows(kind):
    prefix = f"v1/{kind}/{NAMESPACE}/"
    return rpc("kv/range", {"key": encoded(prefix), "range_end": encoded(prefix[:-1] + "0")}).get("kvs", [])


def inventory():
    instance_rows = namespace_rows("instances")
    card_rows = namespace_rows("mdc")
    generate = [row for row in instance_rows if unpack(row["value"]).get("endpoint") == "generate"]
    fleet = {}
    for row in generate:
        item = unpack(row["value"])
        endpoint = item["transport"]["tcp"]
        address = endpoint.split(":", 1)[0]
        node = NODES_BY_IP.get(address)
        if (node is None or node in fleet or HOST_ROLES.get(node) != item["component"]
                or item["namespace"] != NAMESPACE or int(row["lease"]) <= 0):
            raise RuntimeError(f"Unexpected generate registration at {address}")
        worker_id = int(item["instance_id"])
        if worker_id != int(row["lease"]):
            raise RuntimeError("Generate worker and instance lease differ")
        records = [
            other for other in (*instance_rows, *card_rows)
            if other["lease"] == row["lease"] and unpack(other["value"])["instance_id"] == worker_id
        ]
        if len([other for other in records if other in card_rows]) != 1:
            raise RuntimeError("A worker has an ambiguous model-card registration")
        fleet[node] = dict(worker_id=worker_id, component=item["component"], address=address,
                           records=records)
    return fleet


def save_once(target, payload):
    with target.open("x") as stream:
        json.dump(payload, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def withdraw(fleet, receipt):
    evidence = json.loads((ROOT / "production-drain-ok.json").read_text())
    if (evidence["namespace"] != NAMESPACE or not evidence["predecessor_ingress_drained"]
            or set(evidence["retiring_workers"]) != RETIRE or evidence["retiring_all_idle_seconds"] < 45):
        raise RuntimeError("Production route and drain proof is incomplete")
    ids = {node: item["worker_id"] for node, item in fleet.items()}
    if set(fleet) != set(HOST_ROLES) or evidence["worker_ids"] != ids:
        raise RuntimeError("Discovery changed after the drain observation")
    save_once(receipt, {"namespace": NAMESPACE, "original": fleet, "retired": sorted(RETIRE)})
    selected = [row for node in RETIRE for row in fleet[node]["records"]]
    reply = rpc("kv/txn", {
        "compare": [{"key": row["key"], "target": "MOD", "result": "EQUAL", "mod_revision": row["mod_revision"]}
                    for row in selected],
        "success": [{"request_delete_range": {"key": row["key"]}} for row in selected],
    })
    if not reply.get("succeeded") or set(inventory()) != KEEP:
        raise RuntimeError("Exact post-withdrawal state was not acknowledged")


def restore(receipt, nodes):
    snapshot = json.loads(receipt.read_text())
    if snapshot["namespace"] != NAMESPACE or not nodes <= RETIRE:
        raise RuntimeError("Wrong rollback snapshot or targets")
    for node in sorted(nodes):
        rows = snapshot["original"][node]["records"]
        missing = []
        for row in rows:
            items = rpc("kv/range", {"key": row["key"]}).get("kvs", [])
            if items:
                if len(items) != 1 or any(items[0][k] != row[k] for k in ("lease", "value")):
                    raise RuntimeError("A different registration owns the key")
            else:
                missing.append(row)
        if not missing:
            continue
        lease = rpc("lease/timetolive", {"ID": rows[0]["lease"]})
        if int(lease.get("TTL", -1)) <= 0:
            raise RuntimeError("The original lease expired. Start the original container to register.")
        reply = rpc("kv/txn", {
            "compare": [{"key": row["key"], "target": "VERSION", "result": "EQUAL", "version": "0"}
                        for row in missing],
            "success": [{"request_put": {field: row[field] for field in ("key", "value", "lease")}}
                        for row in missing],
        })
        if not reply.get("succeeded"):
            raise RuntimeError("A competing change prevented the guarded rollback")
    if not nodes <= set(inventory()):
        raise RuntimeError("Discovery does not show all restored members")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("observe", "withdraw", "restore"))
    parser.add_argument("--node", action="append", choices=sorted(RETIRE), default=[])
    args = parser.parse_args()
    receipt = ROOT / "production-discovery-original.json"
    if args.action != "observe" and datetime.now(START.tzinfo) < START:
        raise RuntimeError("The authorized production window has not begun")
    if args.action == "withdraw":
        withdraw(inventory(), receipt)
    elif args.action == "restore":
        restore(receipt, set(args.node))
    print(json.dumps({node: {k: v for k, v in item.items() if k != "records"} for node, item in inventory().items()}))


if __name__ == "__main__":
    main()
