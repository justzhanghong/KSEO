"""Detect consecutive exclamation marks and finish the current SSE turn."""

import json
import re


LIMIT = 32
MAX_EVENT_BYTES = 4 << 20
MAX_PENDING_BYTES = 16 << 20
END_EVENT = re.compile(rb'(?:\r\n|\r(?!\n)|(?<!\r)\n){2}')
EXCLAMATIONS = re.compile(r'[!！]+')
PATHS = {'/v1/messages', '/v1/chat/completions'}
MESSAGE_USAGE = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')


class EventFrames:
    def __init__(self):
        self.pending = bytearray()

    def feed(self, data):
        cursor = max(len(self.pending) - 4, 0)
        self.pending.extend(data)
        first = 0
        while match := END_EVENT.search(self.pending, cursor):
            cursor = match.end()
            if cursor == len(self.pending) and self.pending[-1] == 13:
                break
            yield bytes(self.pending[first:cursor])
            first = cursor
        del self.pending[:first]

    def flush(self):
        tail = bytes(self.pending)
        self.pending.clear()
        return tail


def payload(frame):
    lines = [line[5:].removeprefix(b' ') for line in frame.splitlines() if line.startswith(b'data:')]
    if not lines or lines == [b'[DONE]']:
        return {}
    try:
        decoded = json.loads(b'\n'.join(lines))
    except (ValueError, RecursionError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def event(data, name=None):
    prefix = f'event: {name}\n' if name else ''
    return (prefix + 'data: ' + json.dumps(data, separators=(',', ':')) + '\n\n').encode()


def mapping(value):
    return value if isinstance(value, dict) else {}


def objects(values):
    return (item for item in values if isinstance(item, dict)) if isinstance(values, list) else ()


def index_of(item, fallback=0):
    value = item.get('index', fallback)
    return value if type(value) is int else fallback


class JSONCharacters:
    """Decode punctuation escapes in incremental tool-argument JSON strings."""

    def __init__(self):
        self.pending = ''

    def feed(self, text):
        if not self.pending and '\\' not in text:
            return text
        source, self.pending = self.pending + text, ''
        parts = []
        start = 0
        while (slash := source.find('\\', start)) >= 0:
            parts.append(source[start:slash])
            if slash + 1 >= len(source) or (source[slash + 1] == 'u' and slash + 6 > len(source)):
                self.pending = source[slash:]
                return ''.join(parts)
            code = source[slash + 2:slash + 6]
            if source[slash + 1] == 'u' and re.fullmatch(r'[0-9a-fA-F]{4}', code):
                parts.append(chr(int(code, 16)))
                start = slash + 6
            else:
                parts.append(' ')
                start = slash + 2
        parts.append(source[start:])
        return ''.join(parts)


class StreamGuard:
    def __init__(self, path, mode):
        self.messages = path == '/v1/messages'
        self.mode = mode
        self.runs = {}
        self.tool_decoders = {}
        self.frames = []
        self.frame_bytes = 0
        self.pending_tools = set()
        self.open_blocks = {}
        self.completed_tools = set()
        self.finished_choices = set()
        self.choices = set()
        self.chat_meta = {}
        self.usage = {}
        self.hit = None
        self.bypassed = False
        self.native_end = False

    def fields(self, item):
        if self.messages:
            index = index_of(item)
            if item.get('type') == 'content_block_start':
                block = mapping(item.get('content_block'))
                for kind in ('text', 'thinking'):
                    if isinstance(block.get(kind), str):
                        yield (kind, index), block[kind]
            delta = mapping(item.get('delta'))
            for kind, field in (('text', 'text'), ('thinking', 'thinking'), ('tool', 'partial_json')):
                if isinstance(delta.get(field), str):
                    yield (kind, index), delta[field]
            return
        for choice in objects(item.get('choices')):
            index, delta = index_of(choice), mapping(choice.get('delta'))
            for kind, value in (('text', delta.get('content')),
                                ('thinking', delta.get('reasoning_content') or delta.get('reasoning'))):
                if isinstance(value, str):
                    yield (kind, index), value
            for order, tool in enumerate(objects(delta.get('tool_calls'))):
                argument = mapping(tool.get('function')).get('arguments')
                if isinstance(argument, str):
                    yield ('tool', index, index_of(tool, order)), argument
            legacy = mapping(delta.get('function_call')).get('arguments')
            if isinstance(legacy, str):
                yield ('tool', index, 'legacy'), legacy

    def detect(self, item):
        if self.hit:
            return
        for key, text in self.fields(item):
            if key[0] == 'tool':
                text = self.tool_decoders.setdefault(key, JSONCharacters()).feed(text)
            if not text:
                continue
            length = 0
            for match in EXCLAMATIONS.finditer(text):
                length = len(match[0]) + (self.runs.get(key, 0) if match.start() == 0 else 0)
                if length >= LIMIT:
                    self.hit = key[0]
                    return
                if match.end() != len(text):
                    length = 0
            self.runs[key] = length

    def record(self, item):
        if self.messages:
            category = item.get('type')
            if category == 'content_block_start':
                self.open_blocks[index_of(item)] = mapping(item.get('content_block')).get('type')
            elif category == 'content_block_stop':
                if self.open_blocks.pop(index_of(item), None) == 'tool_use':
                    self.completed_tools.add(index_of(item))
            self.native_end |= category == 'message_stop'
        else:
            self.finished_choices.update(index_of(choice) for choice in objects(item.get('choices'))
                                         if choice.get('finish_reason') is not None)

    def observe_tools(self, item):
        if self.messages:
            if item.get('type') == 'content_block_start' and mapping(item.get('content_block')).get('type') == 'tool_use':
                self.pending_tools.add(index_of(item))
            if item.get('type') == 'content_block_stop':
                self.pending_tools.discard(index_of(item))
        else:
            for choice in objects(item.get('choices')):
                index, delta = index_of(choice), mapping(choice.get('delta'))
                if delta.get('tool_calls') or delta.get('function_call'):
                    self.pending_tools.add(index)
                if choice.get('finish_reason') is not None:
                    self.pending_tools.discard(index)

    def flush(self):
        for frame, item in self.frames:
            self.record(item)
            yield frame
        self.frames.clear()
        self.frame_bytes = 0

    def feed(self, frame):
        item = payload(frame)
        self.native_end |= frame.strip() == b'data: [DONE]'
        usage = item.get('usage') or mapping(item.get('message')).get('usage')
        if isinstance(usage, dict):
            self.usage.update(usage)
        if not self.messages:
            self.chat_meta.update({key: item[key] for key in
                                  ('id', 'object', 'created', 'model', 'system_fingerprint', 'service_tier') if key in item})
            self.choices.update(index_of(choice) for choice in objects(item.get('choices')))
        if self.bypassed:
            yield frame
            return
        self.detect(item)
        if self.mode == 'observe':
            self.record(item)
            yield frame
            return
        if self.hit:
            return
        self.observe_tools(item)
        if not self.pending_tools and not self.frames:
            self.record(item)
            yield frame
            return
        self.frames.append((frame, item))
        self.frame_bytes += len(frame)
        if self.frame_bytes > MAX_PENDING_BYTES:
            self.bypassed = True
        if not self.pending_tools or self.bypassed:
            yield from self.flush()

    def finish(self):
        if self.messages:
            for index in sorted(self.open_blocks):
                tag = 'content_block_stop'
                yield event({'type': tag, 'index': index}, tag)
            tag = 'message_delta'
            # Claude Code stops its agent loop on end_turn and can resume a truncated turn.
            reason = 'tool_use' if self.completed_tools else 'max_tokens'
            delta = {'type': tag, 'delta': {'stop_reason': reason, 'stop_sequence': None}}
            if self.usage:
                delta['usage'] = {key: self.usage[key] for key in MESSAGE_USAGE if key in self.usage}
            yield event(delta, tag)
            yield event({'type': 'message_stop'}, 'message_stop')
        else:
            reason = 'length' if self.hit == 'tool' else 'stop'
            choices = [{'index': index, 'delta': {}, 'finish_reason': reason}
                       for index in sorted((self.choices or {0}) - self.finished_choices)]
            if choices:
                yield event({**self.chat_meta, 'choices': choices})
            if self.usage:
                yield event({**self.chat_meta, 'choices': [], 'usage': self.usage})
            yield b'data: [DONE]\n\n'
