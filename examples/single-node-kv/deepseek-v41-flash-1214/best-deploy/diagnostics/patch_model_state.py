"""Record actual decoder replay row selection in the installed V4.1 model state."""
from hashlib import sha256
import json
from pathlib import Path
import sys


def main():
    original, output = map(Path, sys.argv[1:])
    data = original.read_bytes()
    source = data.decode()
    anchor = 'from vllm.v1.core.sched.output import NewRequestData\n'
    if source.count(anchor) != 1:
        raise ValueError('Unexpected model-state import anchor')
    source = source.replace(anchor, anchor +
        'from vllm.v1.core.sched.kseo_mfu_shapes import add_model_batch as kseo_mfu_model_batch\n'
        'from vllm.distributed.parallel_state import get_tensor_model_parallel_rank\n'
        'from vllm.logger import init_logger\n', 1)
    anchor = 'from vllm.v1.worker.utils import AttentionGroup\n'
    if source.count(anchor) != 1:
        raise ValueError('Unexpected model-state logger anchor')
    source = source.replace(anchor, anchor + '\n\nkseo_mfu_logger = init_logger(__name__)\n', 1)
    anchor = '        return attn_metadata\n\n    def _upload_replay_start'
    if source.count(anchor) != 1:
        raise ValueError('Unexpected model-state observation anchor')
    source = source.replace(anchor,
        '        if not for_capture and get_tensor_model_parallel_rank() == 0:\n'
        '            kseo_mfu_model_batch(self, input_batch, kseo_mfu_logger)\n'
        + anchor, 1)
    compile(source, str(output), 'exec')
    encoded = source.encode()
    output.write_bytes(encoded)
    receipt = {'original_sha256':sha256(data).hexdigest(),'patched_sha256':sha256(encoded).hexdigest(),
               'compile_ok':True,'observation_only':True}
    output.with_name('model-state-manifest.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
