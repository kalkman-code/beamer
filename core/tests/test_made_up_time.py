import queue
import socket
import threading
import time
import unittest

from core.tests import made_up_time


@made_up_time.each_test
class MadeUpTimeTests(unittest.TestCase):
    def test_a_sleep_takes_exactly_its_length(self):
        began = time.monotonic()
        time.sleep(3600)
        self.assertEqual(time.monotonic() - began, 3600)

    def test_time_stands_still_while_another_thread_works(self):
        done = threading.Event()

        def work():
            sum(range(2_000_000))
            done.set()

        threading.Thread(target=work).start()
        began = time.monotonic()
        self.assertTrue(done.wait(0.001))
        self.assertEqual(time.monotonic(), began)

    def test_threads_wake_in_the_order_of_their_deadlines(self):
        woken = []
        threads = [threading.Thread(target=lambda delay=delay: (time.sleep(delay), woken.append(delay)))
                   for delay in (3, 1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(woken, [1, 2, 3])

    def test_a_held_lock_lets_time_pass(self):
        lock = threading.Lock()
        lock.acquire()
        began = time.monotonic()
        self.assertFalse(lock.acquire(timeout=2))
        self.assertEqual(time.monotonic() - began, 2)

    def test_a_queue_times_out_when_nothing_comes(self):
        began = time.monotonic()
        with self.assertRaises(queue.Empty):
            queue.Queue().get(timeout=5)
        self.assertEqual(time.monotonic() - began, 5)

    def test_a_stream_keeps_its_bytes_then_ends(self):
        near, far = socket.socketpair()
        near.sendall(b"abcdef")
        near.close()
        self.assertEqual([far.recv(4), far.recv(4), far.recv(4)], [b"abcd", b"ef", b""])

    def test_a_reader_and_a_full_stream_obey_their_timeouts(self):
        near, far = socket.socketpair()
        far.settimeout(1)
        with self.assertRaises(socket.timeout):
            far.recv(1)
        near.settimeout(1)
        with self.assertRaises(socket.timeout):
            near.sendall(bytes(2 * made_up_time.SOCKET_BYTES))

    def test_a_connection_needs_a_listener(self):
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", 9))
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        near = socket.create_connection(listener.getsockname())
        far, address = listener.accept()
        self.assertEqual(address, near.getsockname())
        far.sendall(b"x")
        self.assertEqual(near.recv(1), b"x")


class RealTimeAfterwardsTests(unittest.TestCase):
    def test_the_real_modules_come_back(self):
        case = MadeUpTimeTests("test_a_sleep_takes_exactly_its_length")
        self.assertTrue(case.run().wasSuccessful())
        self.assertIs(time.sleep, __import__("time").sleep)
        self.assertIs(threading, __import__("threading"))


if __name__ == "__main__":
    unittest.main()
