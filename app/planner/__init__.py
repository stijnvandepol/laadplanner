"""Laadplanner: plans charging and discharging of home batteries.

The core (core.py) is a pure function without network or database. sources.py fetches prices and weather,
shadow.py compares the planner with the Homey script, control.py answers the Homey link and config.py holds
the household profile."""

__version__ = '1.2.0'
