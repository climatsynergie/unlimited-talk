"""One bounded DB connection queues worker jobs without false pool exhaustion."""
from concurrent.futures import ThreadPoolExecutor,TimeoutError
from contextlib import contextmanager
import threading
import unittest
from app.telephony.pool.worker import Worker

class WorkerDatabaseTests(unittest.TestCase):
    def test_serial_connection_is_queued_before_checkout(self):
        first_entered=threading.Event();release=threading.Event();second_attempted=threading.Event()
        class Engine:
            busy=False
            @contextmanager
            def begin(self):
                if self.busy:raise RuntimeError('second checkout exceeded the one-connection budget')
                self.busy=True
                try:yield object()
                finally:self.busy=False
        worker=Worker(Engine(),None,None,None)
        def first(db):
            first_entered.set()
            if not release.wait(3):raise RuntimeError('first transaction was never released')
            return 1
        def second():
            second_attempted.set()
            return worker.db(lambda db:2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(worker.db,first)
            self.assertTrue(first_entered.wait(1))
            b=pool.submit(second)
            self.assertTrue(second_attempted.wait(1))
            try:
                with self.assertRaises(TimeoutError):b.result(timeout=.05)
            finally:release.set()
            self.assertEqual(a.result(timeout=2),1)
            self.assertEqual(b.result(timeout=2),2)
