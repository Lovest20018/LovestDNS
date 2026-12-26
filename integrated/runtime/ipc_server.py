"""Bound admission to local socket workers before allocating threads."""
import socketserver
import threading


class BoundedThreadingMixIn(socketserver.ThreadingMixIn):
    daemon_threads = True

    def __init__(self, *args, max_workers, busy_response, **kwargs):
        if max_workers < 1:
            raise ValueError('IPC worker limit must be positive')
        self.slots = threading.BoundedSemaphore(max_workers)
        self.busy_response = busy_response
        super().__init__(*args, **kwargs)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            try:
                # Even the rejection path must never block the accept loop.
                request.setblocking(False)
                request.sendall(self.busy_response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


if hasattr(socketserver, 'UnixStreamServer'):
    class BoundedUnixStreamServer(BoundedThreadingMixIn, socketserver.UnixStreamServer):
        """Unix stream server with a fixed worker limit and a busy JSON reply."""
else:
    class BoundedUnixStreamServer:
        def __init__(self, *args, **kwargs):
            raise OSError('Unix stream sockets are unavailable on this platform')
