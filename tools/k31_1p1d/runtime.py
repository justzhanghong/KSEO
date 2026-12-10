"""Read the frozen run identity in the controller and its remote helpers."""
from datetime import datetime
from pathlib import Path

from settings import NODES, RETIRE, KEEP, ROLES, ZONE, context

RUN = context()
SITE = RUN["site"]
CFG = SITE["production"]
ADDR = {n: SITE["nodes"][str(n)]["address"] for n in NODES}
PROD = CFG["namespace"]
MODEL = CFG["model"]
ROOT = Path(SITE["remote_root"]) / RUN["id"]
PYTHON = SITE["remote_python"]
EXPERIMENT = RUN["id"] + "-exp"
START = datetime.fromisoformat(RUN["start"])
CUTOFF = datetime.fromisoformat(RUN["cutoff"])
FALLBACK = datetime.fromisoformat(RUN["fallback"])
RESTORE = datetime.fromisoformat(RUN["restore"])
DEADLINE = datetime.fromisoformat(RUN["deadline"])
ETCD = f"http://{ADDR[3]}:29379"
MASTER = f"{ADDR[3]}:29511"
INGRESS = f"http://{ADDR[5]}:18080"
LAB = "http://127.0.0.1:27680"
PREFIX = "kseo-" + RUN["id"]
RESTORE_UNIT = PREFIX + "-recover-node"
JOB = PREFIX + "-experiment"


def now():
    return datetime.now(ZONE)


def calendar(when):
    return when.strftime("%Y-%m-%d %H:%M:%S") + " Asia/Shanghai"
