"""Pegasus adapter exceptions shared by flow and source modules."""


class PegasusError(RuntimeError):
    """Base error for the Pegasus adapter."""


class PegasusUnsupportedQuery(PegasusError):
    """The MVP Pegasus adapter cannot express this query."""


class PegasusAutomationError(PegasusError):
    """Pegasus UI did not reach the expected state."""


class PegasusNoFlightDate(PegasusError):
    """The Pegasus calendar shows a day number but no price for this date."""
