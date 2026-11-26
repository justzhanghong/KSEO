"""Gateway backend metrics collection; preserve labels and fail on unknown sources."""
import json
import re
import urllib.request

SAMPLE=re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?(\s+.+)$')


def label_metrics(text, backend):
    lines=[]
    for line in text.splitlines():
        if not line or line.startswith('#'):lines.append(line);continue
        match=SAMPLE.fullmatch(line)
        if not match:raise ValueError('unparseable backend Prometheus sample')
        name,labels,value=match.groups()
        if labels and re.search(r'\bkseo_backend\s*=',labels):raise ValueError('reserved backend label collision')
        label='kseo_backend='+json.dumps(backend)
        labels='{'+(labels[1:-1]+',' if labels and labels!='{}' else '')+label+'}'
        lines.append(name+labels+value)
    return '\n'.join(lines)+'\n'


def collect(backends,timeout=10):
    if not backends:raise ValueError('no registered backend metrics source')
    output=[];comments=set()
    for backend,config in sorted(backends.items()):
        with urllib.request.urlopen(config['metrics_url'],timeout=timeout) as response:
            if response.status!=200:raise ValueError('backend metrics unavailable')
            text=response.read().decode()
        if not text.strip() or 'vllm:' not in text:raise ValueError('backend metrics empty or missing real vLLM metrics')
        for line in label_metrics(text,backend).splitlines():
            if line.startswith('#'):
                if line in comments:continue
                comments.add(line)
            output.append(line)
    return '\n'.join(output)+'\n'
