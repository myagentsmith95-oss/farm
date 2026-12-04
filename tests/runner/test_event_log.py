"""Production in-memory EventLog: the supervisor's single writer."""
from farm.runner.event_log import InMemoryEventLog
from farm.testing.clock import FakeClock
from tests.contracts.event_log_suite import EventLogContract, EventLogRig


class TestRunnerEventLog(EventLogContract):
    def make_rig(self):
        clock = FakeClock()
        return EventLogRig(log=InMemoryEventLog(clock_ns=clock.now_ns), clock=clock)
