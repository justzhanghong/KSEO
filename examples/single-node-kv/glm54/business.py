"""Apply GLM-5.4 runtime settings to the previous Day0 replay contract."""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

root = Path.cwd()
base = root / 'examples/single-node-kv/deepseek-v41-flash-1214/validation'
sys.path.insert(0,str(base))
import performance
import replay


if __name__=='__main__':
    port = 'http://127.0.0.1:18080'
    replay.MODEL = 'GLM-5.4'
    replay.CONTEXT = 1048576
    performance.METRICS.clear()
    performance.METRICS.update(frontend=port+'/metrics',nodeA=port+'/metrics/nodeA',
                               mooncake='http://127.0.0.1:19003/metrics')
    if (root/'deploymentB.json').is_file():
        performance.METRICS.update(nodeB=port+'/metrics/nodeB')
    source = root/'data/business-replay-v3/source_profile.jsonl.gz'
    args = SimpleNamespace(base=port,model=Path('/data/b300/models/GLM-5.4'),
                           out=Path('results/replay-c140'),source=source,
                           source_sha256=(root/'replay.sha256').read_text().split()[0],
                           candidate_manifest=root/'deployment.json')
    asyncio.run(replay.run(args))
