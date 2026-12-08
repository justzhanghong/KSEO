"""Exercise the candidate with a local upstream and prove socket cancellation."""
import asyncio
import json
from aiohttp import ClientError, ClientSession, web
from aiohttp.test_utils import TestServer

from serve import create_app
from stream_guard import event, payload


def messages(tag):
    return [event({'type':'message_start','message':{'id':'test-message','type':'message','role':'assistant',
                   'content':[],'model':'fixture','usage':{'input_tokens':12,'output_tokens':0}}},'message_start'),
            event({'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}},'content_block_start'),
            event({'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':tag},
                   'usage':{'input_tokens':12,'output_tokens':3}},'content_block_delta')]


def chat(text, stop=None):
    return event({'id':'chatcmpl-fixture','object':'chat.completion.chunk','model':'fixture','created':1,
                  'choices':[{'index':0,'delta':{'content':text},'finish_reason':stop}]})


async def main():
    stopped = {name:asyncio.Event() for name in ('messages','chat')}
    normal = b''.join(messages('valid' + '!'*31) + [event({'type':'content_block_stop','index':0},'content_block_stop'),
        event({'type':'message_delta','delta':{'stop_reason':'end_turn','stop_sequence':None},
               'usage':{'input_tokens':12,'output_tokens':3}},'message_delta'),
        event({'type':'message_stop'},'message_stop')])

    async def fixture(req):
        args = await req.json()
        if not args.get('stream'):
            return web.json_response({'unchanged': True})
        res = web.StreamResponse(headers={'Content-Type':'text/event-stream'})
        await res.prepare(req)
        if args.get('normal'):
            await res.write(normal)
            return res
        name = 'messages' if req.path == '/v1/messages' else 'chat'
        first = messages('Visible before the loop ' + '!'*31) if name == 'messages' else [chat('Visible before the loop ' + '!'*31)]
        limit = event({'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'！'},
                       'usage':{'input_tokens':12,'output_tokens':4}},'content_block_delta') if name=='messages' else chat('！')
        try:
            for piece in first:
                await res.write(piece)
            cut = limit.index(b'\\uff01') + 3
            await res.write(limit[:cut])
            await asyncio.sleep(.02)
            await res.write(limit[cut:])
            while True:
                await asyncio.sleep(.025)
                if req.transport is None or req.transport.is_closing():
                    stopped[name].set()
                    break
                await res.write(b': ping\n\n')
        except (ConnectionResetError, ClientError, asyncio.CancelledError):
            stopped[name].set()
        return res

    app = web.Application()
    app.router.add_post('/{tail:.*}', fixture)
    async with TestServer(app) as upstream, TestServer(create_app(str(upstream.make_url('/')).rstrip('/'),
                                                                stream_guard_mode='abort')) as proxy:
        async with ClientSession() as client:
            async def request(path, body):
                async with client.post(proxy.make_url(path), json=body, timeout=5) as response:
                    assert response.status == 200
                    return await response.read()

            checked = await asyncio.gather(request('/v1/messages',{'stream':True}),
                                           request('/v1/chat/completions',{'stream':True}),
                                           request('/v1/messages',{'stream':True,'normal':True}),
                                           request('/v1/chat/completions',{'stream':False}))
            msg, openai, passthrough, nonstream = checked
            assert passthrough == normal and json.loads(nonstream) == {'unchanged': True}
            assert b'event: error' not in msg and msg.endswith(b'data: {"type":"message_stop"}\n\n')
            assert b'"stop_reason":"max_tokens"' in msg and b'"output_tokens":4' in msg
            assert openai.endswith(b'data: [DONE]\n\n') and b'"finish_reason":"stop"' in openai
            assert b'!'*32 not in msg+openai and b'\\uff01' not in msg+openai
            await asyncio.wait_for(asyncio.gather(*(wait.wait() for wait in stopped.values())), timeout=2)
    print(json.dumps({'http_regression':'passed','backend_connections_closed': sorted(stopped),
                      'normal_wire_unchanged':True,'nonstream_unchanged':True,'normal_terminal_for_both':True}))


if __name__ == '__main__':
    asyncio.run(main())
