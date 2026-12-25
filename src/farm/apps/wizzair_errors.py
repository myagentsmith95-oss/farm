"""Wizz Air adapter exceptions shared by flow and source modules."""


class WizzAirError(RuntimeError):
    """Base error for the Wizz Air adapter."""


class WizzAirUnsupportedQuery(WizzAirError):
    """The MVP Wizz Air adapter cannot express this query."""


class WizzAirAutomationError(WizzAirError):
    """Wizz Air UI did not reach the expected state."""
