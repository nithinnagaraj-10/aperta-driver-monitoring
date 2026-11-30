"""
vehicle.py - Interface for vehicle-side safety actions (hazard lights,
controlled slowdown).

IMPORTANT - what is and is not implemented:

* This project runs on a laptop with a webcam. It has NO connection to a
  vehicle, so the default adapter (`NoVehicleAdapter`) reports every action
  as *unavailable* and does nothing. Nothing in this code base simulates or
  pretends to control a vehicle.
* Real hazard-light activation or a controlled slowdown must go through the
  vehicle manufacturer's own interfaces (an ADAS / "driver-unresponsive"
  function behind a certified gateway), developed to ISO 26262 functional
  safety, with redundant driver-state confirmation. Writing raw CAN frames
  from an application is unsafe and, on public roads, illegal in most places.
  docs/VEHICLE_INTEGRATION.md describes how an approved integration would
  plug in here.

The emergency workflow (emergency.py) calls `on_driver_unresponsive()` and
logs whatever the adapter reports, so a real adapter can be dropped in
without touching the rest of the system.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


@dataclass
class ActionResult:
    action: str
    performed: bool
    detail: str

    def to_dict(self) -> dict:
        return {"action": self.action, "performed": self.performed, "detail": self.detail}


class VehicleAdapter:
    """Base class for a vehicle integration. Subclasses must be backed by real,
    certified hardware/APIs and must report honestly what they did."""

    name = "base"

    def capabilities(self) -> Dict[str, dict]:
        raise NotImplementedError

    def activate_hazard_lights(self) -> ActionResult:
        raise NotImplementedError

    def request_controlled_slowdown(self) -> ActionResult:
        raise NotImplementedError

    def on_driver_unresponsive(self) -> list:
        """Called once when the emergency workflow escalates. Returns ActionResults."""
        caps = self.capabilities()
        out = []
        if caps.get("hazard_lights", {}).get("available"):
            out.append(self.activate_hazard_lights())
        if caps.get("controlled_slowdown", {}).get("available"):
            out.append(self.request_controlled_slowdown())
        return out


class NoVehicleAdapter(VehicleAdapter):
    """Default: no vehicle connected. Every capability is reported as unavailable."""

    name = "none"
    REASON = "No vehicle interface connected - requires a manufacturer-approved integration"

    def capabilities(self) -> Dict[str, dict]:
        return {
            "hazard_lights": {"available": False, "reason": self.REASON},
            "controlled_slowdown": {
                "available": False,
                "reason": "Requires an OEM ADAS interface with ISO 26262 functional safety; never done from an app"},
            "vehicle_speed": {"available": False, "reason": "Use the browser's GPS speed (shown when location is shared)"},
        }

    def activate_hazard_lights(self) -> ActionResult:
        return ActionResult("hazard_lights", False, self.REASON)

    def request_controlled_slowdown(self) -> ActionResult:
        return ActionResult("controlled_slowdown", False, self.REASON)

    def on_driver_unresponsive(self) -> list:
        return [self.activate_hazard_lights(), self.request_controlled_slowdown()]
