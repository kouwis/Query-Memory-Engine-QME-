"""The background worker. When nobody asks anything, it finishes what was left for later."""
import threading
import time

LEARN_EVERY = 20        # questions. New questions bring new names for the dictionary


class BackgroundWorker:
    def __init__(self, engine, quiet_seconds=2.0):
        """quiet_seconds: work only when nobody asked anything for this long."""
        self.engine, self.quiet_seconds = engine, quiet_seconds
        self.stopping = threading.Event()
        self.learned = -LEARN_EVERY
        self.thread = threading.Thread(target=self.run, name="qme background", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stopping.set()
        self.thread.join()

    def run(self):
        last_time = 0
        more = False
        while not self.stopping.wait(0.5):
            engine = self.engine
            if engine.asking or time.time() - max(engine.last_asked, last_time) < self.quiet_seconds:
                continue
            try:
                more = engine.quiet_work(only_one=True)
                if engine.asked - self.learned >= LEARN_EVERY:
                    self.learned = engine.asked
                    self.learn()
            except Exception as problem:            # the next quiet moment tries again
                engine.last_problem = problem
                more = False
            last_time = 0 if more else time.time()      # more to read? Then go on at once

    def learn(self):
        for table in list(self.engine.tables):
            self.engine.dictionary.understand(table)
            self.engine.dictionary.suggest(table)       # does nothing without an AI
