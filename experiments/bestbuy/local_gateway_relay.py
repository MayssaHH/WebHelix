"""Connect the isolated CLI loopback to the host's single scoped budget gateway."""

import asyncio
import sys


async def serve(side, path, port):
    async def handle(reader, writer):
        peer = None
        try:
            if side == "host":
                incoming, peer = await asyncio.open_connection("127.0.0.1", port)
            else:
                incoming, peer = await asyncio.open_unix_connection(path)

            async def copy(source, dest):
                while data := await source.read(65536):
                    dest.write(data)
                    await dest.drain()
                if dest.can_write_eof():
                    dest.write_eof()

            await asyncio.gather(copy(reader, peer), copy(incoming, writer))
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
            if peer:
                peer.close()

    if side == "host":
        server = await asyncio.start_unix_server(handle, path)
    else:
        server = await asyncio.start_server(handle, "127.0.0.1", port)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve(sys.argv[1], sys.argv[2], int(sys.argv[3])))
