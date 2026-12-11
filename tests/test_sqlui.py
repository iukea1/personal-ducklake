"""stock_lake.sqlui's Origin proxy: only listed origins get the UI's own Origin; everything else passes unchanged."""
import asyncio

from stock_lake import sqlui

UI = 'http://localhost:4214'
ALLOWED = {'https://box.example.ts.net:14213', 'http://localhost:4213'}


def head(*lines):
    return b'\r\n'.join([b'POST /ddb/run HTTP/1.1', b'Host: box.example.ts.net:14213', *lines])


def test_listed_origin_and_referer_are_rewritten():
    out, raw = sqlui.rewrite_head(head(b'Origin: https://box.example.ts.net:14213',
                                       b'Referer: https://box.example.ts.net:14213/notebook/x?y=1',
                                       b'Content-Length: 8'), UI, ALLOWED)
    assert b'Origin: http://localhost:4214' in out
    assert b'Referer: http://localhost:4214/notebook/x?y=1' in out
    assert b'Host: box.example.ts.net:14213' in out and not raw
    assert sqlui.content_length(out) == 8


def test_other_origins_pass_unchanged():
    for o in (b'https://evil.example', b'https://box.example.ts.net:14213.evil.example', b'null'):
        out, _ = sqlui.rewrite_head(head(b'Origin: ' + o, b'Referer: ' + o + b'/x'), UI, ALLOWED)
        assert b'Origin: ' + o in out and b'localhost:4214' not in out


def test_chunked_and_upgrade_switch_to_raw():
    assert sqlui.rewrite_head(head(b'Transfer-Encoding: chunked'), UI, ALLOWED)[1]
    assert sqlui.rewrite_head(head(b'Upgrade: websocket'), UI, ALLOWED)[1]
    assert sqlui.content_length(head()) == 0


def test_proxy_end_to_end():
    """Two keep-alive requests through the proxy reach a fake UI with Origin rewritten and the body intact."""
    async def run():
        seen = []

        async def fake_ui(r, w):
            for _ in range(2):
                h = await r.readuntil(b'\r\n\r\n')
                body = await r.readexactly(sqlui.content_length(h[:-4]))
                seen.append((h, body))
                w.write(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok')
                await w.drain()
            w.close()

        ui = await asyncio.start_server(fake_ui, 'localhost', 0)
        ui_port = ui.sockets[0].getsockname()[1]
        px = await asyncio.start_server(sqlui.proxy_handler(ui_port, ALLOWED), '127.0.0.1', 0)
        r, w = await asyncio.open_connection('127.0.0.1', px.sockets[0].getsockname()[1])
        for body in (b'SELECT 1', b'SELECT 22'):
            w.write(head(b'Origin: https://box.example.ts.net:14213', b'Content-Length: %d' % len(body))
                    + b'\r\n\r\n' + body)
            await w.drain()
            await r.readuntil(b'ok')
        w.close()
        px.close()
        ui.close()
        return seen, ui_port

    seen, ui_port = asyncio.run(run())
    assert [b for _, b in seen] == [b'SELECT 1', b'SELECT 22']
    assert all(f'Origin: http://localhost:{ui_port}'.encode() in h for h, _ in seen)
