"""Synthetic PG SSLRequest terminator: TLS client -> plaintext disposable PG.

Single-worker bounded streaming per connection: no asynchronous TLS transport
flow-control state, protocol/credential logging, query rewriting or buffering rows.
This models the ingress boundary, never the actual Amvera infrastructure.
"""
import select
import socket
import ssl
import struct
import threading


def exact(sock,length):
    data=b''
    while len(data)<length:
        part=sock.recv(length-len(data))
        if not part:raise EOFError
        data+=part
    return data


def handle(front,context):
    backend=None
    try:
        front.settimeout(120)
        if exact(front,8)!=struct.pack('!II',8,80877103):return
        front.sendall(b'S')
        front=context.wrap_socket(front,server_side=True)
        front.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        backend=socket.create_connection(('ksu-managed-source',5432),timeout=120)
        backend.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        while True:
            # SSL may already have decrypted bytes when the raw descriptor is
            # no longer readable. Consume pending bytes before select().
            ready=[front] if front.pending() else select.select([front,backend],[],[],120)[0]
            if not ready:return
            for source in ready:
                data=source.recv(65536)
                if not data:return
                (backend if source is front else front).sendall(data)
    except (OSError,ssl.SSLError,EOFError):pass
    finally:
        for sock in (front,backend):
            if sock is not None:
                try:sock.shutdown(socket.SHUT_RDWR)
                except OSError:pass
                sock.close()


def main():
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain('/tls/cert.pem','/tls/key.pem')
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        listener.bind(('0.0.0.0',5432));listener.listen(64)
        while True:
            front,_=listener.accept()
            threading.Thread(target=handle,args=(front,context),daemon=True).start()


if __name__=='__main__':main()
