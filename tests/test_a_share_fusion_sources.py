"""Transport failures must terminate without converting partial responses to data."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_sources import BoundedSocket


class Socket:
    def __init__(self, chunks):self.chunks=iter(chunks);self.sent=[];self.timeouts=[]
    def settimeout(self,value):self.timeouts.append(value)
    def sendall(self,data):self.sent.append(data)
    def recv(self,count):return next(self.chunks)


class TransportTests(unittest.TestCase):
    def test_preserves_bytes_and_rejects_eof(self):
        source=Socket([b'abc',b'']);guard=BoundedSocket(source,clock=lambda:0)
        self.assertEqual(guard.send(b'query'),5)
        self.assertEqual(source.sent,[b'query'])
        self.assertEqual(guard.recv(8192),b'abc')
        with self.assertRaisesRegex(ConnectionError,'EOF'):guard.recv(8192)

    def test_partial_reads_do_not_extend_response_deadline(self):
        now=[0];source=Socket([b'partial',b'never consumed'])
        guard=BoundedSocket(source,timeout=30,clock=lambda:now[0]);guard.send(b'query')
        now[0]=29;self.assertEqual(guard.recv(8192),b'partial')
        now[0]=31
        with self.assertRaisesRegex(TimeoutError,'DEADLINE'):guard.recv(8192)


if __name__=='__main__':unittest.main()
