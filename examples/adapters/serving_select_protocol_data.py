"""从冻结配对数据提取两个独立协议负载；不生成或修改模型token。"""
from pathlib import Path
import gzip
import hashlib
import json



def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def select(source, destination):
    manifest_path = source / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    if manifest.get('kind') != 'synthetic_workload_not_measured_result':
        raise ValueError('仅选择冻结的配对输入，不转换实测结果种类')
    if destination.exists():
        raise ValueError('已存在协议负载，不覆盖')
    destination.mkdir(parents=True)
    results = []
    for protocol, identity in [('messages', 'kseo_messages_v1'), ('completions', 'openai_completions_v1')]:
        directory = destination / protocol
        directory.mkdir()
        cases = []
        for original in manifest['cases']:
            if Path(original['file']).name != original['file']:
                raise ValueError('配对负载文件必须是当前目录内的文件名')
            path = source / original['file']
            if sha(path) != original['sha256']:
                raise ValueError('配对负载摘要改变')
            count = 0
            seen_ids = set()
            with gzip.open(path, 'rt', encoding='utf-8') as stream, (directory / path.name).open('xb') as raw:
                with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as output:
                    for line in stream:
                        row = json.loads(line)
                        if not isinstance(row.get('request_id'), str) or not row['request_id'] or row['request_id'] in seen_ids:
                            raise ValueError('配对请求ID缺失或重复')
                        seen_ids.add(row['request_id'])
                        tokens = row['payloads']['completions']['prompt']
                        if not isinstance(tokens, list) or any(type(token) is not int or token < 0 for token in tokens):
                            raise ValueError('配对模型输入必须为实际token列表')
                        if len(tokens) != row['input_tokens'] or digest(tokens) != row['prompt_tokens_sha256']:
                            raise ValueError('配对模型输入摘要或长度不符')
                        selected = {key: value for key, value in row.items() if key != 'payloads'}
                        selected.update(request_id=row['request_id'] + '-' + protocol,
                                        pair_request_id=row['request_id'], payload=row['payloads'][protocol], protocol=identity)
                        output.write((json.dumps(selected, ensure_ascii=False, separators=(',', ':')) + '\n').encode())
                        count += 1
            if count != original['requests']:
                raise ValueError('配对请求数不符')
            cases.append({**original, 'protocol': identity, 'sha256': sha(directory / path.name)})
        result = {key: value for key, value in manifest.items() if key != 'cases'}
        result.update(protocol=identity, paired_manifest_sha256=sha(manifest_path), cases=cases)
        target = directory / 'manifest.json'
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        results.append(dict(protocol=identity, path=str(target.resolve()), sha256=sha(target), requests=sum(c['requests'] for c in cases)))
    return results


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    result = select(args.source.resolve(), args.out.resolve())
    print(json.dumps(dict(kind='synthetic_workload_not_measured_result', manifests=result), ensure_ascii=False))


if __name__ == '__main__':
    main()
