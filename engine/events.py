"""
User-facing trading events: signals, orders and exits.

The engine logs them to the "engine.events" logger. They propagate to the
root logger like any other record, so they reach the console and log file.
A front end that wants to show them, such as the GUI log panel, attaches its
own handler to this logger; the engine does not know who is listening.
"""

import logging

EVENTS_LOGGER_NAME = "engine.events"

events = logging.getLogger(EVENTS_LOGGER_NAME)
