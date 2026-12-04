"""Synthetic TLS ingress with one explicit lost-COMMIT-response fault, never production."""
import asyncio
from pathlib import Path
import ssl
import struct

CONTROL=Path('/test-control/drop-commit')


async def handle(reader,writer):
    backend=None
    try:
        if await reader.readexactly(8)!=struct.pack('!II',8,80877103):return
        writer.write(b'S');await writer.drain()
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain('/tls/cert.pem','/tls/key.pem')
        await writer.start_tls(context)
        incoming,backend=await asyncio.open_connection('ksu-managed-source',5432)
        async def front():
            try:
                while data:=await reader.read(65536):backend.write(data);await backend.drain()
            finally:backend.close()
        async def back():
            try:
                while True:
                    kind=await incoming.readexactly(1);header=await incoming.readexactly(4)
                    length=struct.unpack('!I',header)[0]
                    if not 4<=length<=64*1024*1024:raise ValueError('Synthetic protocol bound')
                    payload=await incoming.readexactly(length-4)
                    if kind==b'C' and payload==b'COMMIT\0' and CONTROL.exists():
                        CONTROL.unlink();writer.close();backend.close();return
                    writer.write(kind+header+payload);await writer.drain()
            finally:writer.close()
        await asyncio.gather(front(),back())
    except (ConnectionError,OSError,ssl.SSLError,asyncio.IncompleteReadError):pass
    finally:
        writer.close()
        if backend:backend.close()


async def main():
    server=await asyncio.start_server(handle,'0.0.0.0',5432)
    async with server:await server.serve_forever()


if __name__=='__main__':asyncio.run(main())
